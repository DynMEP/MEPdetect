"""Canonical YOLO taxonomy, drawing-family splits and label validation."""
import hashlib
import json
import shutil
import yaml

SPLITS = ("train", "val", "test")
EXTENSIONS = {".jpg", ".jpeg", ".png"}


def images(path, split):
    return sorted(p for p in (path / "images" / split).glob("*")
                  if p.is_file() and p.suffix.lower() in EXTENSIONS)


def read_classes(path):
    names = (path / "classes.txt").read_text(encoding="utf-8-sig").splitlines()
    if not names or any(not n.strip() for n in names) or len(set(names)) != len(names):
        raise ValueError("Canonical class names must be unique and nonempty")
    return names


def check_archive_taxonomy(root, expected):
    """Read only class metadata from a YOLO export, never a download script."""
    if (root / "classes.txt").is_file() and read_classes(root) != expected:
        raise ValueError("Archive classes disagree with the requested order")
    for name in ("data.yaml", "data.yml"):
        path = root / name
        if not path.is_file():
            continue
        if path.stat().st_size > 1024 * 1024:
            raise ValueError("Class declaration exceeds one MiB")
        spec = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        if not isinstance(spec, dict) or spec.get("nc", len(expected)) != len(expected):
            raise ValueError("Invalid taxonomy or class count")
        names = spec.get("names", expected)
        if isinstance(names, dict):
            if sorted(names) != list(range(len(names))):
                raise ValueError("Class indices must be contiguous and zero based")
            names = [names[i] for i in range(len(names))]
        if names != expected:
            raise ValueError("Imported class order differs from declared taxonomy")


def labels(path, num_classes):
    rows = []
    seen = set()
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 5 or not 0 <= int(parts[0]) < num_classes:
            raise ValueError(f"Invalid class or row in {path.name}")
        x, y, w, h = map(float, parts[1:])
        if not (0 < w <= 1 and 0 < h <= 1 and w/2-1e-6 <= x <= 1-w/2+1e-6
                and h/2-1e-6 <= y <= 1-h/2+1e-6):
            raise ValueError(f"Invalid box in {path.name}")
        box = (x, y, w, h)
        if box in seen:
            raise ValueError(f"Duplicate or conflicting box in {path.name}")
        seen.add(box)
        rows.append(parts)
    return rows


def read_groups(path):
    file = path / "source_groups.json"
    if not file.is_file():
        raise ValueError("Provide source_groups.json mapping every image filename to its project ID "
                         "(group all revisions, tiles and derivatives together)")
    groups = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(groups, dict) or any(not isinstance(v, str) or not v.strip() for v in groups.values()):
        raise ValueError("Invalid source_groups.json")
    return groups


def check_groups(path, groups):
    ownership = {}
    seen = set()
    for split in SPLITS:
        for img in images(path, split):
            group = groups.get(img.name)
            if img.name.casefold() in seen or not group or group != group.strip():
                raise ValueError("Missing or ambiguous source-group mapping for " + img.name)
            seen.add(img.name.casefold())
            if ownership.setdefault(group.casefold(), split) != split:
                raise ValueError("Project or drawing family appears in multiple splits")
    return ownership


def grouped_split(path, train_ratio, val_ratio):
    groups = read_groups(path)
    if not 0 < train_ratio < 1 or not 0 < val_ratio < 1 - train_ratio:
        raise ValueError("Expected positive train, validation and test fractions")
    check_groups(path, groups)
    if any(images(path, split) for split in ("val", "test")):
        raise ValueError("Source-group splitting requires an unsplit dataset")
    files = images(path, "train")
    families = sorted({groups[f.name].casefold() for f in files},
                      key=lambda s: hashlib.sha256(s.encode()).digest())
    if len(families) < 3:
        raise ValueError("At least three independent source groups are required for train/val/test")
    t = min(len(families)-2, max(1, int(len(families)*train_ratio)))
    v = min(len(families)-1, t + max(1, int(len(families)*val_ratio)))
    assignments = {g: ("train" if i < t else "val" if i < v else "test")
                   for i, g in enumerate(families)}
    moves = []
    for img in files:
        split = assignments[groups[img.name].casefold()]
        if split == "train":
            continue
        label = path / "labels" / "train" / (img.stem + ".txt")
        if not label.exists():
            raise ValueError("Missing labels for " + img.name)
        for item, parent in [(img, "images"), (label, "labels")]:
            dest = path / parent / split / item.name
            if dest.exists():
                raise ValueError("Split would overwrite an existing sample")
            moves.append((item, dest))
    moved = []
    try:
        for src, dest in moves:
            src.rename(dest)
            moved.append((src, dest))
    except Exception:
        for src, dest in reversed(moved):
            dest.rename(src)
        raise


def merge(source, target):
    if source.resolve() == target.resolve():
        raise ValueError("Cannot merge a dataset into itself")
    source_names, target_names = read_classes(source), read_classes(target)
    if set(source_names) - set(target_names):
        raise ValueError("Source has classes outside the target taxonomy")
    remap = [target_names.index(name) for name in source_names]
    src_groups = read_groups(source)
    target_groups = read_groups(target) if any(images(target, s) for s in SPLITS) else {}
    target_splits = check_groups(target, target_groups)
    for group, split in check_groups(source, src_groups).items():
        if target_splits.get(group, split) != split:
            raise ValueError("Merge would cause source-group leakage")
    plans = []
    seen = {hashlib.sha256(img.read_bytes()).digest(): split
            for split in SPLITS for img in images(target, split)}
    planned_labels = set()
    for split in SPLITS:
        for img in images(source, split):
            dest = target / "images" / split / (source.name + "_" + img.name)
            lab = target / "labels" / split / (dest.stem + ".txt")
            fingerprint = hashlib.sha256(img.read_bytes()).digest()
            if seen.get(fingerprint, split) != split:
                raise ValueError("Duplicate image would cross splits")
            if str(lab).casefold() in planned_labels:
                raise ValueError("Ambiguous destination label")
            planned_labels.add(str(lab).casefold())
            rows = labels(source / "labels" / split / (img.stem + ".txt"), len(source_names))
            body = "".join(" ".join([str(remap[int(r[0])]), *r[1:]]) + "\n" for r in rows)
            if dest.exists() or lab.exists():
                if (dest.is_file() and lab.is_file() and lab.read_text() == body
                        and dest.read_bytes() == img.read_bytes() and target_groups.get(dest.name) == src_groups[img.name]):
                    continue
                raise ValueError("Existing destination sample conflicts: " + dest.name)
            if fingerprint in seen:
                raise ValueError("Duplicate image in merge")
            seen[fingerprint] = split
            plans.append((img, dest, lab, body))
            target_groups[dest.name] = src_groups[img.name]
    created = []
    temporary = target / "source_groups.json.tmp"
    try:
        for img, dest, lab, body in plans:
            created.append(dest)
            shutil.copyfile(img, dest)
            created.append(lab)
            lab.write_text(body, encoding="utf-8")
        temporary.write_text(json.dumps(target_groups), encoding="utf-8")
        temporary.replace(target / "source_groups.json")
    except Exception:
        for file in created:
            file.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)
        raise
    return len(plans)
