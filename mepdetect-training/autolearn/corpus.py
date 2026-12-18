"""Import immutable independently reviewed tiles from a trusted local manifest."""
import argparse
import hashlib
import io
import json
import math
import os
import random
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np
import yaml
from PIL import Image

from .registry import sha256
from .store import artifact, audit, get, items, now, put, scope, settings, transaction, uid


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def verify_labels(text, names):
    boxes = set()
    occupied = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        tokens = line.split()
        if len(tokens) != 5:
            raise ValueError('Expected class and four YOLO box coordinates')
        cid = int(tokens[0])
        x, y, w, h = map(float, tokens[1:])
        if not 0 <= cid < len(names) or not all(map(math.isfinite, (x, y, w, h))):
            raise ValueError('Invalid class or nonfinite box')
        if (not 0 < min(w, h) <= max(w, h) <= 1 or min(x-w/2, y-h/2) < -1e-6
                or max(x+w/2, y+h/2) > 1+1e-6):
            raise ValueError('Box outside image')
        coordinates = tuple(round(value, 6) for value in (x, y, w, h))
        if coordinates in occupied:
            raise ValueError('Duplicate annotation' if occupied[coordinates] == cid
                             else 'Conflicting class IDs for one box')
        occupied[coordinates] = cid
        boxes.add((cid, x, y, w, h))
    return boxes


def _bands(dhash):
    # A distance <= 2 must preserve at least one of these disjoint bit bands.
    return ((0, dhash >> 42), (1, (dhash >> 21) & 0x1fffff), (2, dhash & 0x1fffff))


class _SplitIndex:
    """Reserve assignment before derivatives are used, including across imports."""
    def __init__(self, db, project=None):
        self.db = db
        self.bands = defaultdict(list)
        for record in items(db, 'fingerprints'):
            if project is not None or record['split'] != 'train':
                self._remember(record)
        if project is None:
            return  # Read-only lookup for protected images during generation.
        self.index = {r['id']: r['split'] for r in items(db, 'split_assignment')}
        self.reserve('project:' + project.strip().casefold(), 'train')
        for d in items(db, 'drawings'):
            self.reserve('source:' + d['sha256'], 'train')

    def _remember(self, record):
        for key in _bands(record['hash']):
            self.bands[key].append(record)

    def reserve(self, key, split):
        if key in self.index:
            if self.index[key] != split:
                raise ValueError('Project, source or near-duplicate crosses split')
        else:
            self.index[key] = split
            put(self.db, 'split_assignment', dict(id=key, split=split))

    def check(self, row, digest, thumb):
        split = row['split']
        keys = ['project:' + row['source_project'].strip().casefold(), 'source:' + row['source_sha256'],
                'source:' + digest, 'thumbnail:' + _sha((thumb // 8).tobytes())]
        if row.get('source_family'):
            keys.append('family:' + row['source_family'].strip().casefold())
        for key in keys:
            self.reserve(key, split)
        dhash, near = self.near_match(thumb, split, digest)
        record = dict(id=digest, split=split, hash=dhash, thumb=thumb.tobytes().hex())
        put(self.db, 'fingerprints', record)
        self._remember(record)
        return near

    def near_match(self, thumb, split, digest=None):
        tiny = cv2.resize(thumb, (9, 8), interpolation=cv2.INTER_AREA)
        dhash = int.from_bytes(np.packbits(tiny[:, 1:] > tiny[:, :-1]).tobytes(), 'big')
        near = False
        for key in _bands(dhash):
            for old in self.bands.get(key, ()):
                if (dhash ^ old['hash']).bit_count() > 2 or old['id'] == digest:
                    continue
                prev = np.frombuffer(bytes.fromhex(old['thumb']), np.uint8).reshape(thumb.shape)
                if cv2.absdiff(thumb, prev).mean() < 2:
                    if old['split'] != split:
                        raise ValueError('Visually near-identical tile crosses split')
                    near = True
        return dhash, near


def _validate_sample(row, image, labels, data):
    if image.suffix.lower() not in ('.png', '.jpg', '.jpeg'):
        raise ValueError('Invalid training image')
    with Image.open(io.BytesIO(data)) as raw:
        width, height = raw.size
        if (raw.format not in ('PNG', 'JPEG') or width * height > 16777216
                or min(width, height) < 10 or raw.getexif().get(274, 1) != 1):
            raise ValueError('Expected an upright PNG or JPEG tile up to 16 MP')
    with Image.open(io.BytesIO(data)) as raw:
        raw.verify()
    gray = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise ValueError('Invalid training image')
    if row.get('expected_count', len(labels)) != len(labels):
        raise ValueError('Missing or unexpected annotations')
    if 'expected_class_counts' in row:
        observed = Counter(str(k) for k, *_ in labels)
        if observed != Counter(row['expected_class_counts']):
            raise ValueError('Class counts disagree with independent review')
    if row.get('unknown_boxes') and row['split'] == 'train':
        raise ValueError('Unmapped objects cannot be treated as background in training')
    for left, top, right, bottom in row.get('unknown_boxes', []):
        if not (0 <= left < right <= width and 0 <= top < bottom <= height):
            raise ValueError('Invalid unknown xyxy box')
    return cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA)


def import_corpus(directory, manifest, tenant, project):
    """Source project assignments survive future corpus versions and revisions."""
    directory = Path(directory)
    manifest = Path(manifest).resolve()
    spec = json.loads(manifest.read_text(encoding='utf8'))
    corpus_id = uid()
    target = directory / 'corpora' / corpus_id
    target.mkdir(parents=True)
    try:
        with transaction(directory) as db:
            cfg = settings(db)
            expected = {'tenant': tenant, 'project': project}
            if (spec.get('authorized_for') != expected or not cfg['enabled'] or
                    any(cfg.get(k, v) != v for k, v in expected.items())):
                raise ValueError('Project-specific training authorization required')
            if spec['classes'] != cfg['classes'] or not spec['classes']:
                raise ValueError('Canonical classes do not match project')
            if not all(isinstance(spec.get(k), str) and spec[k].strip()
                       for k in ('reviewer', 'authorization_reference')):
                raise ValueError('Independent reviewer and authorization reference required')
            if spec.get('review_minutes') is not None and not 0 <= spec['review_minutes'] < math.inf:
                raise ValueError('Invalid review duration')
            index = _SplitIndex(db, project)
            counters = {'train': 0, 'val': 0, 'test': 0}
            distribution = {split: Counter() for split in counters}
            seen, persisted = set(), []
            near, used = 0, 0
            quota = int(os.getenv('AUTOLEARN_DATASET_BYTES', str(2 * 1024**3)))
            for n, row in enumerate(spec['samples']):
                split = row['split']
                if row.get('authorized_for', expected) != expected:
                    raise ValueError('Sample authorization differs from the target project')
                if 'candidate_ids' in row and (
                        row.get('authorized_for') != expected or row.get('source_project') != project
                        or split != 'train' or not row.get('reviewer') or not row.get('authorization_reference')):
                    raise ValueError('Reviewed candidates require project-specific training authorization')
                if split not in counters or row.get('complete') is not True or not row.get('revision'):
                    raise ValueError('Complete annotation, revision and a known split are required')
                if row.get('kind') not in ('verified', 'pseudo') or (split != 'train' and row['kind'] != 'verified'):
                    raise ValueError('Evaluation requires verified samples')
                if (not isinstance(row.get('source_project'), str) or not row['source_project'].strip()
                        or not re.fullmatch('[a-f0-9]{64}', row.get('source_sha256', ''))):
                    raise ValueError('Missing source lineage or invalid SHA-256')
                image = artifact(manifest.parent, row['image'])
                label = artifact(manifest.parent, row['label'])
                used += image.stat().st_size + label.stat().st_size
                if used > quota or label.stat().st_size > 2**20 or image.stat().st_size > 64 * 2**20:
                    raise ValueError('Corpus byte budget exceeded')
                body = label.read_bytes()
                labels = verify_labels(body.decode('utf8'), cfg['classes'])
                data = image.read_bytes()
                digest = _sha(data)
                if digest in seen:
                    raise ValueError('Duplicate tile in corpus')
                seen.add(digest)
                thumb = _validate_sample(row, image, labels, data)
                near += index.check(row, digest, thumb)
                stem = f'{n:07d}'
                image_rel = f'images/{split}/{stem}{image.suffix.lower()}'
                label_rel = f'labels/{split}/{stem}.txt'
                for rel, content in ((image_rel, data), (label_rel, body)):
                    (target / rel).parent.mkdir(parents=True, exist_ok=True)
                    (target / rel).write_bytes(content)
                counts = Counter(box[0] for box in labels)
                distribution[split].update(counts)
                persisted.append(dict(row, image=image_rel, label=label_rel, sha256=digest,
                                      label_sha256=_sha(body), distribution=counts))
                counters[split] += 1
            if not counters['val'] or not counters['test']:
                raise ValueError('Independent validation and protected test projects required')
            payload = json.dumps(dict(spec, samples=persisted), allow_nan=False).encode('utf8')
            (target / 'manifest.json').write_bytes(payload)
            warnings = []
            for split, counts in distribution.items():
                if counters[split] and (len(counts) < len(cfg['classes'])
                                        or max(counts.values()) > 5 * min(counts.values())):
                    warnings.append('Missing classes or >5x imbalance in ' + split)
            if near:
                warnings.append(f'{near} near-duplicate samples within splits')
            entry = dict(id=corpus_id, created=now(), counts=counters, classes=cfg['classes'],
                         manifest_sha256=_sha(payload), verified=spec.get('synthetic') is False,
                         distribution=distribution, warnings=warnings)
            put(db, 'corpora', entry)
            audit(db, 'corpus.import', corpus_id)
            return entry
    except BaseException:
        shutil.rmtree(target)
        raise


def load_corpus(directory, corpus_id):
    """Read only a registered, unchanged corpus in the requested project."""
    with transaction(directory) as db:
        entry = get(db, 'corpora', corpus_id)
        cfg = settings(db)
    base = artifact(directory, 'corpora/' + entry['id'])
    payload = artifact(base, 'manifest.json').read_bytes()
    if _sha(payload) != entry.get('manifest_sha256'):
        raise ValueError('Unsealed or modified corpus manifest')
    spec = json.loads(payload)
    if not cfg['enabled'] or cfg['classes'] != spec['classes']:
        raise ValueError('Disabled project or changed corpus taxonomy')
    return base, spec, entry


def read_sample(base, row, names):
    data = artifact(base, row['image']).read_bytes()
    body = artifact(base, row['label']).read_bytes()
    if _sha(data) != row['sha256'] or _sha(body) != row['label_sha256']:
        raise ValueError('Image or annotations changed since registration')
    return data, verify_labels(body.decode('utf8'), names)


def _replay(directory, corpus_id, skip, rng, config, verified):
    """Weighted sampling without replacement favors rare classes on older sheets."""
    limit = config.get('replay_limit', 100)
    if not limit or not config.get('verified_fraction', 1):
        return []
    with transaction(directory) as db:
        names = settings(db)['classes']
        history = [old for old in items(db, 'corpora') if old['classes'] == names and
                   ('replay_corpora' not in config or old['id'] in config['replay_corpora'])]
    eligible = []
    counts = Counter()
    for entry in reversed(history):
        if (entry['id'] == corpus_id or entry['verified'] != verified or
                not entry['counts']['train']):
            continue
        base, spec, _ = load_corpus(directory, entry['id'])
        for row in spec['samples']:
            if row['split'] != 'train' or row['kind'] != 'verified' or row['sha256'] in skip:
                continue
            skip.add(row['sha256'])
            if rng.random() < config.get('verified_fraction', 1):
                eligible.append((base, row))
                counts.update(row['distribution'])

    def priority(pair):
        weight = max((1 / counts[c] for c in pair[1]['distribution']), default=1 / max(1, len(eligible)))
        return rng.expovariate(weight)

    return sorted(eligible, key=priority)[:limit]


def prepare_run(directory, dataset, corpus_id, dest, config):
    """Create a private per-job training view. Never expose test tiles to YOLO."""
    rng = random.Random(config.get('seed', 0))
    synthetic = artifact(directory, dataset['path'])
    corpus, spec, entry = load_corpus(directory, corpus_id)
    if spec['classes'] != dataset['names']:
        raise ValueError('Dataset and corpus taxonomy differ')
    dest.mkdir(parents=True, exist_ok=True)
    included = set()
    counts = Counter()
    with transaction(directory) as db:
        protected = _SplitIndex(db)
    budget = int(os.getenv('AUTOLEARN_RUN_BYTES', str(4 * 1024**3)))

    def include(base, row, prefix):
        nonlocal budget
        data, labels = read_sample(base, row, spec['classes'])
        if row['kind'] == 'synthetic':
            gray = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
            protected.near_match(cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA), 'train')
        body = ''.join(f'{k} {x} {y} {w} {h}\n' for k, x, y, w, h in sorted(labels)).encode()
        budget -= len(data) + len(body)
        if budget < 0:
            raise ValueError('Run byte budget exceeded')
        for key, content in (('image', data), ('label', body)):
            p = Path(row[key])
            out = dest / p.parent / (prefix + p.name)
            if out in included:
                raise ValueError('Duplicate sample in training view')
            included.add(out)
            out.parent.mkdir(parents=True, exist_ok=True)
            if out.exists() and _sha(out.read_bytes()) != _sha(content):
                raise ValueError('Run inputs changed since previous attempt')
            if not out.exists():
                out.write_bytes(content)
        counts[row['kind'] if row['split'] == 'train' else 'val'] += 1

    stream = synthetic / 'manifest.jsonl'
    if sha256(stream) != dataset.get('manifest_sha256'):
        raise ValueError('Unsealed or modified synthetic dataset')
    skip = {row['sha256'] for row in spec['samples']}
    with stream.open(encoding='utf8') as rows:
        for line in rows:
            row = json.loads(line)
            if row['sha256'] in skip:
                raise ValueError('Duplicate between synthetic and imported corpus')
            if rng.random() < config.get('synthetic_fraction', 1):
                include(synthetic, row, 'syn_')
    for row in spec['samples']:
        if row['split'] == 'test':
            continue
        if row['split'] == 'train':
            fraction = config.get(row['kind'] + '_fraction', 0 if row['kind'] == 'pseudo' else 1)
            if rng.random() >= fraction:
                continue
        include(corpus, row, 'real_')
    replay = _replay(directory, corpus_id, skip, rng, config, entry['verified'])
    for base, row in replay:
        include(base, row, 'replay_' + base.name + '_')
    if sum(counts.values()) == counts['val']:
        raise ValueError('Sampling produced no training images')
    for root in ('images', 'labels'):
        for p in (dest / root).rglob('*'):
            if p.is_file() and p not in included and p.suffix != '.cache':
                raise ValueError('Training view contains unexpected files')
    (dest / 'classes.txt').write_text('\n'.join(dataset['names']) + '\n', encoding='utf8')
    data = dict(path=str(dest.resolve()), train='images/train', val='images/val', names=dataset['names'])
    (dest / 'data.yaml').write_text(yaml.safe_dump(data), encoding='utf8')
    return dict(counts=counts, replay=len(replay))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('tenant', 'project', 'manifest'):
        parser.add_argument(arg)
    args = parser.parse_args()
    print(json.dumps(import_corpus(scope(args.tenant, args.project), args.manifest, args.tenant, args.project)))
