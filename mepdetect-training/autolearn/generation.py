"""Stream reproducible, fully labeled construction-sheet tiles from approved crops."""
import hashlib
import json
import os
import random
import shutil
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
import yaml
from PIL import Image, ImageOps

from .registry import sha256


def _floor_plan(tile, rng):
    """A double-wall corridor, adjacent rooms, door swings and witness lines."""
    size = tile.shape[0]
    unit = max(1, size // 480)
    margin = size // 14
    hall = int(size * rng.uniform(.38, .58))
    width = size // 8
    door = size // 18
    pen = rng.randint(120, 175)
    offset = 3 * unit
    for side in (-1, 1):
        edge = hall + side * width // 2
        outer = margin if side == -1 else size - margin
        x = margin
        while x < size - margin:
            right = min(size - margin, x + rng.randint(size // 6, size // 3))
            if size - margin - right < 2 * door:
                right = size - margin
            hinge = x + (right - x) // 5
            for shift in (0, offset):
                y = edge + side * shift
                wall = outer - side * shift
                cv2.line(tile, (x + shift, y), (x + shift, wall), pen, unit)
                cv2.line(tile, (x, wall), (right, wall), pen, unit)
                cv2.line(tile, (right - shift, y), (right - shift, wall), pen, unit)
                cv2.line(tile, (x, y), (hinge, y), pen, unit)
                cv2.line(tile, (hinge + door, y), (right, y), pen, unit)
            cv2.line(tile, (hinge, edge), (hinge, edge + side * door), pen)
            cv2.ellipse(tile, (hinge, edge), (door, door), 0, 0, 90 * side, pen)
            if size >= 640:
                y = outer + side * margin // 2
                cv2.line(tile, (x, y), (right, y), 185)
                for p in (x, right):
                    cv2.line(tile, (p, outer), (p, y + side * offset), 185)
                cv2.putText(tile, f'{(right-x) * 20} mm', (x + 4, y - 3),
                            cv2.FONT_HERSHEY_SIMPLEX, .32, 140)
            x = right


def _background(size, rng, layout):
    tile = np.full((size, size), rng.randint(238, 255), np.uint8)
    step = rng.randint(70, 155)
    for p in range(rng.randrange(step), size, step):
        cv2.line(tile, (p, 0), (p, size), 225)
        cv2.line(tile, (0, p), (size, p), 225)
    _floor_plan(tile, layout)
    for _ in range(rng.randint(4, 14)):
        x, y = rng.randrange(size), rng.randrange(size)
        w, h = rng.randint(50, 280), rng.randint(25, 180)
        cv2.rectangle(tile, (x, y), (x+w, y+h), rng.randint(130, 200), rng.randint(1, 3))
        if rng.random() < .3:
            for offset in range(0, w-8, 8):
                cv2.line(tile, (x+offset, y), (x+offset+8, y+min(h, 12)), 195)
        label = rng.choice([f'LP-{rng.randint(1, 40)}', f'AHU-{rng.randint(1, 8)}', f'{w*10} mm'])
        cv2.putText(tile, label, (x, y-3), cv2.FONT_HERSHEY_SIMPLEX, .4, 95, 1)
    return tile


def _sprite(ref, rng, size, strength):
    with Image.open(ref['raster_path']) as source:
        ink = ImageOps.invert(source.convert('L'))
    box = ink.point(lambda p: 255 if p > 48 else 0).getbbox()
    if not box:
        raise ValueError('Blank symbol reference')
    ink = ink.crop(box)
    # A reviewer can opt a template into specific semantics-preserving rotations.
    angle = rng.choice(ref.get('allowed_rotations') or [0])
    ink = ink.rotate(angle, expand=True)
    longest = round(max(14, size/22) * rng.uniform(1-.6*strength, 1+.85*strength))
    scale = longest / max(ink.size)
    arr = np.asarray(ink.resize(tuple(max(2, round(s*scale)) for s in ink.size), Image.Resampling.LANCZOS))
    if rng.random() < .7*strength:
        op = cv2.dilate if rng.random() < .65 else cv2.erode
        altered = op(arr, np.ones((2, 2), np.uint8))
        if np.count_nonzero(altered > 48) >= max(4, .6*np.count_nonzero(arr > 48)):
            arr = altered
    y, x = np.where(arr > 32)
    if not len(x):
        raise ValueError('Reference lost its ink at the requested scale')
    return arr[y.min():y.max()+1, x.min():x.max()+1], angle


def _export_coco(directory, names):
    # Two sequential scans keep RAM independent of dataset size.
    with (directory/'annotations.json').open('w', encoding='utf8') as out:
        out.write('{"categories":'+json.dumps([{'id': i, 'name': n} for i,n in enumerate(names)]))
        for key in ('images', 'annotations'):
            out.write(',"'+key+'":[')
            separator = ''
            aid = 0
            with (directory/'manifest.jsonl').open(encoding='utf8') as rows:
                for line in rows:
                    row = json.loads(line)
                    items = [{'id': row['index'], 'file_name': row['image'], 'height': row['size'], 'width': row['size']}]
                    if key == 'annotations':
                        items = []
                        for obj in row['objects']:
                            aid += 1
                            x,y,w,h = obj['bbox']
                            items.append(dict(id=aid,image_id=row['index'],category_id=obj['class_id'],
                                              bbox=[x,y,w,h],area=w*h,iscrowd=0))
                    for item in items:
                        out.write(separator+json.dumps(item))
                        separator = ','
            out.write(']')
        out.write('}')


def generate(directory, refs, names, *, count=100, size=1024, seed=0, check=None,
             max_bytes=None, negative_fraction=.15, augmentation_strength=.5):
    """Caller owns an unpublished staging directory. Returns completed metadata."""
    limit = int(os.getenv('AUTOLEARN_MAX_SAMPLES', '1000'))
    if not 1 <= count <= limit or not 128 <= size <= 2048 or not 0 <= negative_fraction <= 1:
        raise ValueError('Generation request outside configured limits')
    if not refs or any(type(r.get('class_id')) != int or not 0 <= r['class_id'] < len(names) for r in refs):
        raise ValueError('Approved templates with canonical classes are required')
    if (not 0 <= augmentation_strength <= 1 or not names or len(set(names)) != len(names)
            or any(not n.strip() or n.splitlines() != [n] for n in names)):
        raise ValueError('Invalid generation settings or taxonomy')
    for ref in refs:
        if (ref.get('status', 'APPROVED') != 'APPROVED' or ref.get('superseded')
                or set(ref.get('allowed_rotations') or [0]) - {0, 90, 180, 270}):
            raise ValueError('Only reviewed references and right-angle rotations are supported')
    directory = Path(directory)
    (directory/'images/train').mkdir(parents=True, exist_ok=False)
    (directory/'labels/train').mkdir(parents=True)
    rng = random.Random(seed)
    layout = random.Random(seed ^ 0x504C414E)
    noise = np.random.default_rng(seed)
    quota = max_bytes if max_bytes is not None else int(os.getenv('AUTOLEARN_DATASET_BYTES', str(2*1024**3)))
    strength = augmentation_strength
    distribution = Counter()
    used = negatives = 0
    by_class = {}
    for ref in refs:
        by_class.setdefault(ref['class_id'], []).append(ref)
    order = []
    with (directory/'manifest.jsonl').open('w', encoding='utf8', newline='\n') as manifest:
        for i in range(count):
            if check:
                check(i)
            if i % 25 == 0 and shutil.disk_usage(directory).free < size*size*4+32*1024**2:
                raise ValueError('Insufficient disk space')
            tile = _background(size, rng, layout)
            boxes, labels = [], []
            if rng.random() >= negative_fraction:
                for _ in range(rng.randint(1, 12)):
                    if not order:
                        order = list(by_class)
                        rng.shuffle(order)
                    ref = rng.choice(by_class[order[-1]])
                    art, angle = _sprite(ref, rng, size, strength)
                    h,w = art.shape
                    x,y = rng.randrange(size-w+1),rng.randrange(size-h+1)
                    # Limit symbol-symbol occlusion. Wires can cross symbols.
                    if any(x < a+c and x+w > a and y < b+d and y+h > b
                           for a,b,c,d in (obj['bbox'] for obj in boxes)):
                        continue
                    order.pop()
                    if boxes:
                        px, py, pw, ph = boxes[-1]['bbox']
                        px += pw // 2
                        py += ph // 2
                        cx, cy = x + w // 2, y + h // 2
                        pen = rng.choice([1, 1, 2])
                        cv2.line(tile, (px, py), (cx, py), 120, pen)
                        cv2.line(tile, (cx, py), (cx, cy), 120, pen)
                    tile[y:y+h, x:x+w] = np.minimum(tile[y:y+h, x:x+w], 255-art)
                    if rng.random() < .4 * strength and min(h, w) >= 16:
                        # Short scanner dropout at an edge, keeping the original full extent.
                        cv2.line(tile, (x, y+h//2), (x+w//4, y+h//2), 235)
                    if rng.random() < .4:
                        tag = f'LP-{rng.randint(1, 48)}'
                        cv2.putText(tile, tag, (x+w+2, y+h//2), cv2.FONT_HERSHEY_SIMPLEX, .36, 75)
                    cid = ref['class_id']
                    boxes.append(dict(class_id=cid, bbox=[x,y,w,h], symbol=ref['id'], source=ref['drawing_id'],
                                      version=ref.get('version'), revision=ref.get('revision'), angle=angle))
                    labels.append(f'{cid} {(x+w/2)/size:.8f} {(y+h/2)/size:.8f} {w/size:.8f} {h/size:.8f}')
                    distribution[cid] += 1
            if not boxes:
                negatives += 1
            if rng.random() < .7*strength:
                tile = cv2.GaussianBlur(tile, (3,3), .55)
            if rng.random() < .5 * strength:
                length = round(rng.uniform(.65, .92) * size)
                tile = cv2.resize(cv2.resize(tile, (length, length), interpolation=cv2.INTER_AREA),
                                  (size, size), interpolation=cv2.INTER_LINEAR)
            variation = noise.normal(0, rng.uniform(.2, 6) * strength, tile.shape)
            tile = np.clip(tile.astype(np.float32) * rng.uniform(1-.24*strength, 1) +
                           variation, 0, 255).astype(np.uint8)
            stem = f'{i:07d}'
            image = 'images/train/'+stem+'.jpg'
            ok, encoded = cv2.imencode('.jpg', tile, [cv2.IMWRITE_JPEG_QUALITY,
                                                       rng.randint(round(95-45*strength), 95)])
            if not ok:
                raise OSError('Failed to encode training tile')
            data = encoded.tobytes()
            label = 'labels/train/' + stem + '.txt'
            body = '\n'.join(labels).encode('utf8')
            row = json.dumps(dict(index=i, image=image, label=label, size=size, kind='synthetic',
                                  split='train', complete=True, sha256=hashlib.sha256(data).hexdigest(),
                                  label_sha256=hashlib.sha256(body).hexdigest(), objects=boxes))
            (directory/image).write_bytes(data)
            (directory/label).write_bytes(body)
            manifest.write(row+'\n')
            # Reserve space for the streamed COCO export.
            used += len(data) + len(body) + 2*len(row) + 160
            if used > quota:
                raise ValueError('Dataset byte budget exceeded')
    _export_coco(directory,names)
    meta = dict(names=names,count=count,size=size,seed=seed,negative_fraction=negative_fraction,
                negatives=negatives, distribution=dict(distribution), generator_version=2,
                manifest_sha256=sha256(directory/'manifest.jsonl'), augmentation_strength=strength,
                source_drawings=sorted({r['drawing_id'] for r in refs}),kind='synthetic')
    (directory/'metadata.json').write_text(json.dumps(meta,indent=2),encoding='utf8')
    (directory/'classes.txt').write_text('\n'.join(names)+'\n',encoding='utf8')
    (directory/'data.yaml').write_text(yaml.safe_dump(dict(train='images/train',names=names)),encoding='utf8')
    if sum(p.stat().st_size for p in directory.rglob('*') if p.is_file()) > quota:
        raise ValueError('Dataset byte budget exceeded')
    return meta
