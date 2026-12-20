"""Private training API. The authenticated gateway supplies account identity."""

import hashlib
import os
import secrets
import shutil
from pathlib import Path
from typing import Annotated, Literal

import psutil
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse

from . import worker
from .policy import Correction, Extraction, Generation, Review, Settings, TextQuery, Training
from .registry import activate
from .store import artifact, audit, enqueue, get, items, now, put, scope, settings, transaction, uid

router = APIRouter(prefix="/api/autolearn")
runner = None


@router.on_event("startup")
def startup():
    global runner
    if os.getenv("TRAINING_API_KEY") and os.getenv("AUTOLEARN_WORKERS", "1") != "0":
        runner = worker.start()


@router.on_event("shutdown")
def shutdown():
    global runner
    if runner:
        runner[0].set()
        runner[1].join(3)
        runner = None


def workspace(project: str, x_tenant_id: str = Header(), x_api_key: str = Header(default="")):
    expected = os.getenv("TRAINING_API_KEY")
    if not expected or not secrets.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(401, "Private gateway required")
    try:
        yield scope(x_tenant_id, project)
    except KeyError:
        raise HTTPException(404, "Project record not found")
    except ValueError as exc:
        raise HTTPException(422, str(exc))


Directory = Annotated[Path, Depends(workspace)]


def resources(directory):
    import torch

    info = dict(
        cpu_count=os.cpu_count(),
        ram_available_bytes=psutil.virtual_memory().available,
        disk_free_bytes=shutil.disk_usage(directory).free,
        cuda=torch.version.cuda,
        gpu=None,
        vram_bytes=None,
        cuda_available=torch.cuda.is_available(),
        cpu_percent=psutil.cpu_percent(),
        workers=int(os.getenv("AUTOLEARN_WORKERS", "1")),
    )
    if info["cuda_available"]:
        info.update(gpu=torch.cuda.get_device_name(0), vram_bytes=torch.cuda.mem_get_info()[0])
    else:
        import subprocess

        try:
            line = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,memory.free", "--format=csv,noheader,nounits"],
                timeout=2,
                text=True,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).splitlines()[0]
            name, mb = line.rsplit(",", 1)
            info.update(gpu=name + " (CPU runtime)", vram_bytes=int(mb) * 1024**2)
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            pass
    return info


def public(item):
    private = {
        "path",
        "raster_path",
        "tenant",
        "embedding",
        "descriptor",
        "vector",
        "contours",
        "authorization",
        "regions",
        "sources",
        "blocks",
        "inserts",
    }
    return {k: v for k, v in item.items() if k not in private}


@router.get("/state")
def state(directory: Directory):
    with transaction(directory) as db:
        cfg = settings(db)
        result = {
            k: cfg[k]
            for k in (
                "enabled",
                "classes",
                "schedule_hours",
                "min_new_symbols",
                "on_new_class",
                "critical",
                "auto_promote",
                "cycle",
            )
        }
        result.update(can_rollback=bool(cfg["history"]), active=cfg["active"])
        for kind in ("symbols", "candidates", "datasets", "drawings", "corpora", "models"):
            result[kind] = [public(r) for r in items(db, kind) if not r.get("superseded")]
        saved = {r["id"]: r.get("regions", []) for r in items(db, "drawings")}
        for drawing in result["drawings"]:
            drawing["pages"] = [public(p) for p in drawing.get("pages", [])]
            # Regions are operator input: page, boxes, kind and description only.
            drawing["marked_regions"] = [
                dict(page=r["page"], bbox=r["bbox"], kind=r.get("kind", "symbol"),
                     description=r.get("description", ""), text_bbox=r.get("text_bbox"),
                     replaces=r.get("replaces"), counted=bool(r.get("counted")))
                for r in saved.get(drawing["id"], [])
            ]
        for model in result["models"]:
            model["active"] = model["id"] == cfg["active"]
        result["jobs"] = [
            dict(r)
            for r in db.execute(
                "SELECT id,kind,status,created,progress,error,request FROM jobs ORDER BY rowid DESC LIMIT 100"
            )
        ]
        result["audit"] = [
            dict(r)
            for r in db.execute(
                "SELECT created,action,subject AS detail FROM audit ORDER BY seq DESC LIMIT 200"
            )
        ]
        result["reviewed"] = sum(1 for c in result["candidates"] if c.get("reviewed"))
    result["resources"] = resources(directory)
    return result


@router.get("/images/{key}")
def image(key: str, directory: Directory):
    with transaction(directory) as db:
        path = artifact(directory, get(db, "images", key)["path"])
        if not path.is_file() or path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            raise HTTPException(404, "Image unavailable")
        return FileResponse(path, headers={"Cache-Control": "no-store"})


@router.put("/settings")
def configure(payload: Settings, directory: Directory, project: str, x_tenant_id: str = Header()):
    with transaction(directory) as db:
        cfg = settings(db)
        names = payload.classes
        if (
            names[: len(cfg["classes"])] != cfg["classes"]
            or len(set(s.casefold() for s in names)) != len(names)
            or any(not s or s != s.strip() or not s.isprintable() or len(s) > 200 for s in names)
        ):
            raise ValueError("Use unique class names. Existing IDs are append-only")
        if names != cfg["classes"]:
            cfg.pop("thresholds", None)
            put(db, "taxonomies", dict(id=uid(), created=now(), classes=names))
        cfg.update(payload.model_dump(exclude_none=True), project=project, tenant=x_tenant_id)
        if not set(cfg["critical"]).issubset(range(len(names))):
            raise ValueError("Unknown critical class")
        if not cfg["enabled"]:
            db.execute("UPDATE jobs SET status='paused' WHERE status='queued'")
            db.execute("UPDATE jobs SET request='pause' WHERE status='running' AND request IS NULL")
        put(db, "settings", cfg)
        audit(
            db,
            "settings.update",
            f"enabled={cfg['enabled']} auto_promote={cfg['auto_promote']} classes={len(names)}",
        )
    return {"enabled": cfg["enabled"]}


@router.post("/drawings", status_code=202)
def upload(
    directory: Directory,
    file: UploadFile = File(),
    authorized: bool = Form(False),
    revision: str = Form("", max_length=100),
):
    if not authorized:
        raise HTTPException(403, "Private training authorization required")
    name = Path(file.filename or "").name
    suffix = Path(name).suffix.lower()
    if suffix not in {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".dxf"}:
        raise HTTPException(415, "Use PDF, DXF or a supported raster image")
    with transaction(directory) as db:
        if not settings(db)["enabled"]:
            raise ValueError("Enable learning first")
    key = uid()
    target = directory / "drawings" / (key + suffix)
    target.parent.mkdir(exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    try:
        with target.open("xb") as out:
            while chunk := file.file.read(1024**2):
                size += len(chunk)
                if size > 50 * 1024**2:
                    raise HTTPException(413, "Drawing too large")
                digest.update(chunk)
                out.write(chunk)
        if not size:
            raise ValueError("Empty drawing")
        with transaction(directory) as db:
            source = digest.hexdigest()
            ref = "source:" + source
            if db.execute(
                "SELECT 1 FROM records WHERE kind='split_assignment' AND id=?", (ref,)
            ).fetchone():
                if get(db, "split_assignment", ref)["split"] != "train":
                    raise ValueError("Protected source cannot enter training")
            if any(d["sha256"] == source for d in items(db, "drawings")):
                raise ValueError("Drawing already imported")
            put(db, "split_assignment", dict(id=ref, split="train"))
            put(
                db,
                "drawings",
                dict(
                    id=key,
                    created=now(),
                    name=name,
                    revision=revision,
                    path=target.relative_to(directory).as_posix(),
                    sha256=source,
                    authorized=True,
                    training_scope="project",
                ),
            )
            audit(db, "drawing.authorized", key)
            job = enqueue(db, "extract", dict(drawing_id=key, regions=[]))
        return {"id": key, "job_id": job}
    except BaseException:
        target.unlink(missing_ok=True)
        raise


@router.post("/drawings/{key}/extract", status_code=202)
def extract(key: str, payload: Extraction, directory: Directory):
    with transaction(directory) as db:
        drawing = get(db, "drawings", key)
        for region in payload.regions:
            page = next((p for p in drawing.get("pages", []) if p["page"] == region.page), None)
            if not page:
                raise ValueError("Unknown page")
            l, t, r, b = page["extent"]
            for box in (region.bbox, region.text_bbox, region.replaces):
                if box is None:
                    continue
                x, y, right, bottom = box
                if x < l or y < t or right > r or bottom > b:
                    raise ValueError("Region outside drawing")
        return {"job_id": enqueue(db, "extract", dict(drawing_id=key, **payload.model_dump()))}


def variant(directory, db, row, cfg):
    from .vision import _load_image
    from .vision_encoder import features
    from .vision_matching import contours, descriptor
    from .vision_pages import normalize
    from .registry import sha256

    if row.get("variant_id"):
        raise ValueError("A variant already exists. Review it in the library")
    path = artifact(directory, row["raster_path"])
    if sha256(path) != row["raster_sha256"]:
        raise ValueError("Crop changed")
    crop = _load_image(path)
    if min(crop.shape) < 3 or max(crop.shape) > 1024 or crop.std() < 3:
        raise ValueError("Unsuitable reference crop")
    page = get(db, "drawings", row["drawing_id"])["pages"][row["page"] - 1]
    parent = get(db, "symbols", row["symbol_id"]) if row.get("symbol_id") else {}
    name = cfg["classes"][row["class_id"]]
    key = uid()
    ref = {
        k: row[k]
        for k in (
            "drawing_id",
            "source_sha256",
            "tenant",
            "project",
            "revision",
            "training_scope",
            "page",
            "bbox",
            "raster_path",
            "raster_sha256",
            "class_id",
            "allowed_rotations",
        )
    }
    ref.update(
        id=key,
        status="APPROVED",
        reviewed=True,
        created=now(),
        updated=now(),
        version=1,
        method="reviewed_crop",
        provenance="candidate",
        candidate_id=row["id"],
        description=name,
        normalized_description=normalize(name),
        confidence=row["score"],
        orientation=row.get("orientation", 0),
        scale=row.get("scale", 1),
        original_bbox=row["bbox"],
        vector=[],
        embedding=features(crop).tolist(),
        embedding_version="ink16-v1",
        discipline=parent.get("discipline", "unknown"),
        descriptor=descriptor(crop),
        contours=contours(crop),
        coordinate_system=page["coordinate_system"],
        render_scale=page["render_scale"],
    )
    put(db, "symbols", ref)
    put(db, "images", dict(id=key, path=row["raster_path"]))
    row["variant_id"] = key
    audit(db, "variant.created", key)


@router.post("/review")
def review(payload: Review, directory: Directory):
    kind = payload.kind + "s"
    with transaction(directory) as db:
        cfg = settings(db)
        if not cfg["enabled"]:
            raise ValueError("Enable learning first")
        approve = payload.status == "APPROVED"
        if approve and payload.class_id not in range(len(cfg["classes"])):
            raise ValueError("Choose a canonical class")
        known = {r["class_id"] for r in items(db, "symbols") if r["status"] == "APPROVED"}
        for key in dict.fromkeys(payload.ids):
            row = get(db, kind, key)
            if row.get("superseded"):
                raise ValueError("Refresh outdated results")
            put(db, "versions", dict(id=uid(), record=row, kind=kind, timestamp=now()))
            if approve:
                if (kind == "symbols" and row["status"] != "APPROVED") or (
                    kind == "candidates" and payload.save_variant
                ):
                    cfg["approvals"] += 1
                    if payload.class_id not in known:
                        cfg["new_class"] = True
                row.update(class_id=payload.class_id, allowed_rotations=payload.allowed_rotations)
                if kind == "candidates" and payload.save_variant:
                    variant(directory, db, row, cfg)
            row.update(reviewed=True, status=payload.status, updated=now(), version=row["version"] + 1)
            put(db, kind, row)
            audit(db, "review." + payload.status, key)
        put(db, "settings", cfg)
    return {"reviewed": len(set(payload.ids))}


@router.post("/candidates/{key}/correct")
def correct(key: str, payload: Correction, directory: Directory):
    """Move or resize a proposal box and set what it shows. The crop is cut again
    from the page, so a corrected box trains on what the person marked."""
    from .pipeline import page_crop

    with transaction(directory) as db:
        if not settings(db)["enabled"]:
            raise ValueError("Enable learning first")
        row = get(db, "candidates", key)
        if row.get("superseded"):
            raise ValueError("Refresh outdated results")
        put(db, "versions", dict(id=uid(), record=row, kind="candidates", timestamp=now()))
        if payload.bbox is not None:
            drawing = get(db, "drawings", row["drawing_id"])
            page = next((p for p in drawing.get("pages", []) if p["page"] == row["page"]), None)
            if page is None:
                raise ValueError("Unknown page")
            row.update(bbox=list(payload.bbox), **page_crop(directory, db, page, list(payload.bbox), key))
        if payload.symbol_id is not None:
            symbol = get(db, "symbols", payload.symbol_id)
            if symbol.get("superseded"):
                raise ValueError("Refresh outdated results")
            row.update(symbol_id=symbol["id"], class_id=symbol.get("class_id"),
                       description=symbol.get("description"))
        elif (payload.description or "").strip():
            row.update(symbol_id=None, class_id=None, description=payload.description.strip())
        if row["status"] == "UNKNOWN" and row.get("class_id") is not None:
            row["status"] = "REVIEW_REQUIRED"
        row.update(corrected=True, updated=now(), version=row["version"] + 1)
        put(db, "candidates", row)
        audit(db, "candidate.corrected", key)
    return public(row)


@router.post("/drawings/{key}/text")
def text(key: str, payload: TextQuery, directory: Directory):
    """Read native PDF text to describe a marked symbol. Scanned sheets return none."""
    from .registry import checked_path
    from .vision_pages import pdf_words, text_beside, text_inside

    with transaction(directory) as db:
        drawing = get(db, "drawings", key)
    page = next((p for p in drawing.get("pages", []) if p["page"] == payload.page), None)
    if page is None:
        raise ValueError("Unknown page")
    if page["coordinate_system"] != "pdf_points":
        return {"text": "", "bbox": None}
    words = pdf_words(checked_path(directory, drawing), payload.page)
    read = text_beside if payload.mode == "beside" else text_inside
    found, box = read(words, list(payload.bbox), with_box=True)
    return {"text": found, "bbox": box}


@router.get("/drawings/{key}/takeoff")
def takeoff(key: str, directory: Directory):
    """Keep revisions and source units explicit. The client can distinguish pending boxes."""
    from collections import Counter

    with transaction(directory) as db:
        drawing = get(db, "drawings", key)
        rows = [r for r in items(db, "candidates") if r["drawing_id"] == key and not r.get("superseded")]
        names = settings(db)["classes"]
    sheets = []
    for page in drawing.get("pages", []):
        entries = [c for c in rows if c["page"] == page["page"]]
        accepted = [c for c in entries if c["status"] in ("APPROVED", "AUTO_ACCEPTED")]
        sheets.append(
            dict(
                page=page["page"],
                coordinate_system=page["coordinate_system"],
                counts=Counter(names[c["class_id"]] for c in accepted),
                statuses=Counter(c["status"] for c in entries),
                exclusions=page["exclusions"],
                extent=page["extent"],
                detections=[public(c) for c in accepted],
            )
        )
    return dict(drawing_id=key, revision=drawing["revision"], pages=sheets, classes=names)


@router.post("/generate", status_code=202)
def generate(payload: Generation, directory: Directory):
    with transaction(directory) as db:
        if not any(s["status"] == "APPROVED" for s in items(db, "symbols")):
            raise ValueError("Approve at least one template first")
        return {"job_id": enqueue(db, "generate", payload.model_dump())}


@router.post("/train", status_code=202)
def train(payload: Training, directory: Directory):
    with transaction(directory) as db:
        dataset = get(db, "datasets", payload.dataset_id)
        corpora = [
            x
            for x in items(db, "corpora")
            if x["classes"] == dataset["names"]
            and (payload.corpus_id is None or x["id"] == payload.corpus_id)
        ]
        if not corpora or settings(db)["classes"] != dataset["names"]:
            raise ValueError("Import an independently reviewed corpus with matching classes first")
        args = dict(
            dataset_id=dataset["id"],
            corpus_id=corpora[-1]["id"],
            params=payload.model_dump(exclude={"dataset_id", "corpus_id"}),
        )
        return {"job_id": enqueue(db, "train", args)}


@router.post("/jobs/{key}/{action}")
def control(key: str, action: Literal["pause", "resume", "cancel"], directory: Directory):
    with transaction(directory) as db:
        worker.control(db, key, action)
    return {"id": key, "action": action}


@router.post("/models/{key}/activate")
def deploy(key: str, directory: Directory):
    with transaction(directory) as db:
        return {"active": activate(directory, db, key)}


@router.post("/rollback")
def rollback(directory: Directory):
    with transaction(directory) as db:
        return {"active": activate(directory, db, rollback=True)}
