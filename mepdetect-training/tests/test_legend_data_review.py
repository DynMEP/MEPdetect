"""Project-scoped export from adjudicated proposal groups to the sealed corpus."""
import json
from pathlib import Path
import sys

from PIL import Image, ImageDraw
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autolearn.corpus import import_corpus, verify_labels
from autolearn.demo import CLASSES, make_corpus
from autolearn.registry import sha256
from autolearn.review_export import export_page, parse_counts
from autolearn.store import get, put, scope, settings, transaction


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOLEARN_ROOT', str(tmp_path / 'private'))
    directory = scope('t1', 'pilot')
    with transaction(directory) as db:
        put(db, 'settings', dict(settings(db), enabled=True, tenant='t1', project='pilot', classes=CLASSES))
        image = Image.new('L', (320, 160), 255)
        ink = ImageDraw.Draw(image)
        ink.rectangle((0, 0, 49, 49), fill=0)
        ink.rectangle((140, 20, 179, 59), outline=0, width=3)
        ink.ellipse((250, 100, 279, 129), outline=0, width=4)
        path = directory / 'sample.png'
        image.save(path)
        digest = sha256(path)
        put(db, 'split_assignment', dict(id='source:' + digest, split='train'))
        info = dict(page=2, coordinate_system='cad_world', extent=[-40, 20, 120, 100],
                    exclusions=[[-40, 75, -15, 100]], raster_path=path.name,
                    raster_sha256=digest, revision='B')
        put(db, 'drawings', dict(id='drawing', path=path.name, authorized=True, training_scope='project',
                                 sha256=digest, pages=[info], version=2))
        for cid, box in enumerate(([30, 70, 50, 90], [85, 35, 100, 50])):
            put(db, 'candidates', dict(id=f'c{cid}', drawing_id='drawing', tenant='t1', project='pilot',
                                        source_sha256=digest, training_scope='project', page=2, class_id=cid,
                                        bbox=box, reviewed=True, status='APPROVED'))
    return directory


def run(path, **kwargs):
    options = dict(tenant='t1', project='pilot', drawing_id='drawing', page_number=2, reviewer='reviewer',
                   authorization_reference='ok', expected=parse_counts('0=1,1=1'), complete=True)
    options.update(kwargs)
    return export_page(output=path, **options)


def test_masked_cad_page_and_corpus_import(page, tmp_path):
    folder = tmp_path / 'review'
    fragment = run(folder)
    row, = fragment['samples']
    assert row['split'] == 'train' and row['kind'] == 'verified'
    assert row['expected_class_counts'] == {'0': 1, '1': 1}
    assert row['source_page'] == 2 and row['revision'] == 'B'
    with Image.open(folder / row['image']) as image:
        assert image.crop((0, 0, 50, 50)).getextrema() == (255, 255)
        assert image.getpixel((140, 20)) == 0
    labels = verify_labels((folder / row['label']).read_text(), CLASSES)
    assert (0, .5, .25, .125, .25) in labels
    with pytest.raises(FileExistsError):
        run(folder)
    manifest = make_corpus(tmp_path / 'samples', 't1', 'pilot')
    spec = json.loads(manifest.read_text())
    for record in spec['samples']:
        for key in ('image', 'label'):
            record[key] = 'samples/' + record[key]
    spec['samples'].append(dict(row, image='review/' + row['image'], label='review/' + row['label']))
    combined = tmp_path / 'corpus.json'
    combined.write_text(json.dumps(spec))
    entry = import_corpus(page, combined, 't1', 'pilot')
    assert entry['counts'] == {'train': 1, 'val': 2, 'test': 2}
    assert not entry['verified']
    spec['samples'][-1]['authorized_for'] = {'tenant': 'other', 'project': 'pilot'}
    combined.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match='authorization'):
        import_corpus(page, combined, 't1', 'pilot')


def test_pseudo_seam_preserves_every_object_once(page, tmp_path):
    with transaction(page) as db:
        row = get(db, 'candidates', 'c0')
        put(db, 'candidates', dict(row, status='AUTO_ACCEPTED', reviewed=False))
        put(db, 'candidates', dict(row, id='reject', status='REJECTED', reviewed=True))
        put(db, 'candidates', dict(row, id='old', status='UNKNOWN', superseded=True))
    samples = run(tmp_path / 'cut', size=128)['samples']
    assert all(s['kind'] == 'pseudo' for s in samples)
    assert [c for s in samples for c in s['candidate_ids']] == ['c0', 'c1']
    first = samples[0]['tile_xyxy']
    assert first[0] <= 140 and first[2] >= 180


@pytest.mark.parametrize('change', [
    dict(status='REVIEW_REQUIRED'), dict(status='UNKNOWN'), dict(status='REJECTED', reviewed=False),
    dict(tenant='t2'), dict(class_id=None), dict(bbox=[-40, 75, -15, 100]),
])
def test_pending_or_out_of_scope_candidates_fail(page, tmp_path, change):
    with transaction(page) as db:
        put(db, 'candidates', dict(get(db, 'candidates', 'c0'), **change))
    output = tmp_path / 'rejected'
    with pytest.raises(ValueError):
        run(output)
    assert not output.exists()


@pytest.mark.parametrize('change', [
    dict(complete=False), dict(expected={0: 2}), dict(reviewer=' '), dict(authorization_reference=''),
    dict(tenant='t2'), dict(revision='C'), dict(expected={}), dict(page_number=3),
])
def test_completeness_and_ownership_required(page, tmp_path, change):
    with pytest.raises(ValueError):
        run(tmp_path / 'unsafe', **change)
    with pytest.raises(ValueError):
        run(page / 'corpora')


def test_modified_preview_refused(page, tmp_path):
    with transaction(page) as db:
        drawing = get(db, 'drawings', 'drawing')
        drawing['pages'][0]['raster_sha256'] = '0'*64
        put(db, 'drawings', drawing)
    with pytest.raises(ValueError, match='preview'):
        run(tmp_path / 'changed')
