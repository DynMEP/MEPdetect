"""Export one fully reviewed project page as a private YOLO training fragment."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import shutil

import numpy as np
from PIL import Image

from .corpus import verify_labels
from .registry import sha256
from .store import artifact, audit, get, items, now, root, scope, settings, transaction


def parse_counts(text):
    result = {}
    for pair in text.split(','):
        key, value = map(int, pair.split('='))
        if key in result or key < 0 or value < 0:
            raise ValueError('Expected distinct nonnegative class IDs and counts')
        result[key] = value
    return result


def _pixels(page, box, dimensions, *, mask=False):
    """Transform the source extent to the stored, upright preview."""
    x0, y0, x1, y1 = page['extent']
    left, top, right, bottom = box
    width, height = dimensions
    if (not all(math.isfinite(v) for v in (*box, *page['extent'])) or x1 <= x0 or y1 <= y0
            or left >= right or top >= bottom):
        raise ValueError('Invalid page or region extent')
    if page['coordinate_system'] == 'cad_world':
        top, bottom = y1 - bottom, y1 - top
    elif page['coordinate_system'] in ('pixels', 'pdf_points'):
        top, bottom = top - y0, bottom - y0
    else:
        raise ValueError('Unknown page coordinate system')
    sx, sy = width / (x1 - x0), height / (y1 - y0)
    pixels = ((left - x0) * sx, top * sy, (right - x0) * sx, bottom * sy)
    if not mask and any(v < -1e-6 or v > bound + 1e-6
                        for v, bound in zip(pixels, (width, height, width, height))):
        raise ValueError('Candidate outside page')
    a, b, c, d = (round(v, 6) for v in pixels)
    result = max(0, math.floor(a)), max(0, math.floor(b)), min(width, math.ceil(c)), min(height, math.ceil(d))
    if result[0] >= result[2] or result[1] >= result[3]:
        raise ValueError('Region does not intersect preview')
    return result


def _tiles(region, rows, size):
    """Choose a cut close to the midpoint that does not intersect a symbol."""
    for axis in sorted((0, 1), key=lambda i: region[i] - region[i + 2]):
        start = region[axis]
        span = region[axis + 2] - start
        if span <= size:
            continue
        free = np.ones(span, dtype=bool)
        for _, box in rows:
            free[box[axis] - start + 1:box[axis + 2] - start] = False
        margin = span // 4
        cuts = np.flatnonzero(free[margin:span - margin]) + margin
        if len(cuts):
            cut = start + int(cuts[np.argmin(abs(cuts - span // 2))])
            for side in (0, 1):
                tile = list(region)
                tile[axis + (0 if side else 2)] = cut
                selected = [r for r in rows if (r[1][axis] >= cut) == side]
                if selected or not rows:
                    yield from _tiles(tile, selected, size)
            return
    # A dense or very large object can block both cuts. Preserve it intact.
    yield region, rows


def _write(output, image, rows, size, source, classes):
    samples = []
    for region, members in _tiles([0, 0, *image.size], rows, size):
        tile = image.crop(region)
        if tile.getextrema()[0] == 255:
            if members:
                raise ValueError('Annotated tile is blank')
            continue
        stem = f'tile-{len(samples):05d}'
        lines = []
        for row, (x, y, right, bottom) in members:
            center_x = ((x + right) / 2 - region[0]) / tile.width
            center_y = ((y + bottom) / 2 - region[1]) / tile.height
            width, height = (right - x) / tile.width, (bottom - y) / tile.height
            lines.append(f"{row['class_id']} {center_x:.9f} {center_y:.9f} {width:.9f} {height:.9f}")
        body = '\n'.join(lines)
        verify_labels(body, classes)
        tile.save(output / (stem + '.png'))
        (output / (stem + '.txt')).write_text(body, encoding='ascii')
        samples.append(dict(source, image=stem + '.png', label=stem + '.txt',
                            expected_count=len(members), tile_xyxy=region,
                            expected_class_counts=Counter(str(r['class_id']) for r, _ in members),
                            candidate_ids=[r['id'] for r, _ in members]))
    if not samples:
        raise ValueError('No countable page content remains')
    return samples


def export_page(tenant, project, drawing_id, page_number, output, *, reviewer,
                authorization_reference, expected, complete=False, revision=None, size=1024):
    """The operator attests to completeness and provides independent class totals."""
    if complete is not True or not reviewer.strip() or not authorization_reference.strip():
        raise ValueError('Whole-page review and authorization are required')
    if not 128 <= size <= 2048 or page_number < 1:
        raise ValueError('Invalid tile size or page')
    directory = scope(tenant, project)
    output = Path(output).resolve()
    if output.is_relative_to(root()) and not output.is_relative_to(directory / 'exports'):
        raise ValueError('Use a private export folder outside the service data or in this project exports')
    if not (directory / 'state.db').is_file():
        raise ValueError('Unknown project')
    with transaction(directory) as db:
        cfg = settings(db)
        if not cfg['enabled'] or cfg.get('tenant') != tenant or cfg.get('project') != project:
            raise ValueError('Project is disabled or not authorized')
        drawing = get(db, 'drawings', drawing_id)
        digest = drawing['sha256']
        if (drawing.get('authorized') is not True or drawing.get('training_scope') != 'project'
                or get(db, 'split_assignment', 'source:' + digest)['split'] != 'train'
                or sha256(artifact(directory, drawing['path'])) != digest):
            raise ValueError('Drawing changed or is not authorized for private training')
        page = next((p for p in drawing.get('pages', ()) if p['page'] == page_number), None)
        if not page:
            raise ValueError('Unknown page')
        known_revision = page.get('revision') or drawing.get('revision')
        if (revision and known_revision and known_revision != revision) or not (known_revision or revision or '').strip():
            raise ValueError('A consistent page revision is required')
        path = artifact(directory, page['raster_path'])
        if sha256(path) != page.get('raster_sha256'):
            raise ValueError('Page preview changed')
        with Image.open(path) as src:
            if src.width * src.height > 16777216 or min(src.size) < 10:
                raise ValueError('Preview outside corpus limits')
            image = src.convert('L')
        masks = [_pixels(page, box, image.size, mask=True) for box in page['exclusions']]
        for box in masks:
            image.paste(255, box)
        rows = []
        kind = 'verified'
        for row in items(db, 'candidates'):
            if row['drawing_id'] != drawing_id or row['page'] != page_number or row.get('superseded'):
                continue
            if (row['tenant'] != tenant or row['project'] != project or row['source_sha256'] != digest
                    or row['training_scope'] != 'project'):
                raise ValueError('Candidate outside project or source')
            if row['status'] == 'REJECTED' and row.get('reviewed') is True:
                continue
            if row['status'] == 'AUTO_ACCEPTED':
                kind = 'pseudo'
            elif row['status'] != 'APPROVED' or row.get('reviewed') is not True:
                raise ValueError('Resolve all unknowns and review every rejection on this page')
            if type(row['class_id']) is not int or row['class_id'] not in range(len(cfg['classes'])):
                raise ValueError('Unmapped candidate')
            pixels = _pixels(page, row['bbox'], image.size)
            x, y, right, bottom = pixels
            if any(x < c and right > a and y < d and bottom > b for a, b, c, d in masks):
                raise ValueError('Candidate crosses a masked region')
            rows.append((row, pixels))
        if (not expected or any(type(k) is not int or k not in range(len(cfg['classes'])) or
                                type(v) is not int or v < 0 for k, v in expected.items())
                or Counter(expected) != Counter(r['class_id'] for r, _ in rows)):
            raise ValueError('Independent class counts do not match the reviewed page')
        authority = dict(authorized_for=dict(tenant=tenant, project=project), reviewer=reviewer,
                         authorization_reference=authorization_reference)
        source = dict(authority, split='train', source_sha256=digest, source_project=project,
                      source_page=page_number, revision=known_revision or revision, kind=kind,
                      complete=True, source_drawing=drawing_id, source_version=drawing['version'])
        output.mkdir(mode=0o700, exist_ok=False)
        try:
            samples = _write(output, image, rows, size, source, cfg['classes'])
            fragment = dict(authority, classes=cfg['classes'], samples=samples, created=now(),
                            reviewed_counts=expected)
            (output / 'fragment.json').write_text(json.dumps(fragment, indent=2), encoding='utf8')
            audit(db, 'review.export', f'{drawing_id}/{page_number}')
            return fragment
        except BaseException:
            shutil.rmtree(output)
            raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tenant')
    parser.add_argument('project')
    parser.add_argument('drawing_id')
    parser.add_argument('page_number', type=int)
    parser.add_argument('output', type=Path)
    parser.add_argument('--reviewer', required=True)
    parser.add_argument('--authorization-reference', required=True)
    parser.add_argument('--expected', required=True, type=parse_counts, help='Class totals, e.g. 0=4,2=8')
    parser.add_argument('--complete', required=True, action='store_true', help='Attest full page coverage')
    parser.add_argument('--revision')
    parser.add_argument('--size', type=int, default=1024)
    result = export_page(**vars(parser.parse_args()))
    print(json.dumps(dict(tiles=len(result['samples']), kind=result['samples'][0]['kind'])))
