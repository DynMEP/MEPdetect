"""Synthetic fixtures only. No training, private files or network required."""
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autolearn.corpus import import_corpus, load_corpus, prepare_run, read_sample, verify_labels
from autolearn.evaluation import benchmark, bootstrap, compare, evaluate
from autolearn.generation import generate
from autolearn.store import get, items, put, settings, transaction


CLASSES = ['A', 'B', 'Reserved', 'C']


@pytest.fixture
def workspace(tmp_path):
    folder = tmp_path / 'project'
    with transaction(folder) as db:
        put(db, 'settings', dict(settings(db), enabled=True, tenant='tenant', project='pilot', classes=CLASSES))
    return folder


@pytest.fixture
def references(tmp_path):
    refs = []
    for index, cid in enumerate((3, 1)):
        image = Image.new('L', (48, 48), 255)
        draw = ImageDraw.Draw(image)
        if cid == 3:
            draw.rectangle((6, 12, 40, 32), outline=0, width=3)
        else:
            draw.ellipse((6, 6, 40, 40), outline=0, width=3)
        path = tmp_path / f'{index}.png'
        image.save(path)
        refs.append(dict(id=f'symbol{index}', raster_path=str(path), revision='A', drawing_id='sheet',
                         class_id=cid, status='APPROVED', allowed_rotations=[90] if cid == 3 else [0]))
    return refs


def sample(path, idx, split='train', kind='verified'):
    data = np.random.default_rng(idx).integers(150, 255, (96, 96), dtype=np.uint8)
    data[24:72, 24:72] = 10 + idx
    image = path / f'{idx}.png'
    Image.fromarray(data).save(image)
    label = path / f'{idx}.txt'
    label.write_text('1 .5 .5 .5 .5', encoding='ascii')
    return dict(image=image.name, label=label.name, split=split, kind=kind, complete=True,
                source_project='building_' + split, revision='A', source_sha256=f'{idx:064x}')


@pytest.fixture
def spec(tmp_path):
    samples = [sample(tmp_path, 5, 'val'), sample(tmp_path, 65, 'test')]
    return dict(synthetic=True, classes=CLASSES, authorized_for=dict(tenant='tenant', project='pilot'),
                reviewer='fixture', authorization_reference='test', samples=samples)


def register(workspace, spec):
    file = workspace.parent / 'manifest.json'
    file.write_text(json.dumps(spec), encoding='utf8')
    return import_corpus(workspace, file, 'tenant', 'pilot')


def dataset(workspace, references):
    meta = generate(workspace / 'generated', references, CLASSES, count=5, size=160, seed=33)
    return dict(meta, path='generated')


@pytest.mark.parametrize('size', [640, 1024, 1280, 1536])
def test_manifest_coco_yolo_geometry(tmp_path, references, size):
    output = tmp_path / 'version'
    meta = generate(output, references, CLASSES, count=2, seed=33, size=size, negative_fraction=0)
    assert meta['count'] == 2 and meta['negatives'] == 0
    assert abs(meta['distribution'][1] - meta['distribution'][3]) <= 1
    coco = json.loads((output / 'annotations.json').read_text())
    assert [row['name'] for row in coco['categories']] == CLASSES
    assert (output / 'classes.txt').read_text().splitlines() == CLASSES
    rows = (output / 'manifest.jsonl').read_text().splitlines()
    assert len(coco['annotations']) == sum(meta['distribution'].values())
    for line in rows:
        row = json.loads(line)
        assert row['split'] == 'train' and row['complete'] and row['kind'] == 'synthetic'
        with Image.open(output / row['image']) as image:
            assert image.size == (size, size)
        _, labels = read_sample(output, row, CLASSES)
        objects = [o for o in coco['annotations'] if o['image_id'] == row['index']]
        assert len(labels) == len(objects) == len(row['objects'])
        for box, obj in zip(row['objects'], objects):
            x, y, w, h = box['bbox']
            assert box['bbox'] == obj['bbox'] and w*h == obj['area']
            cid = box['class_id']
            assert obj['category_id'] == cid
            if cid == 3:
                assert box['angle'] == 90 and h > w
            coords = ((x+w/2)/size, (y+h/2)/size, w/size, h/size)
            assert any(k == cid and np.allclose(geom, coords) for k, *geom in labels)


def test_generation_determinism_negatives_and_budgets(tmp_path, references, monkeypatch):
    config = dict(count=4, seed=23, size=160, negative_fraction=1)
    first = generate(tmp_path/'first', references, CLASSES, **config)
    second = generate(tmp_path/'second', references, CLASSES, **config)
    assert first == second and first['negatives'] == 4
    assert not json.loads((tmp_path/'first/annotations.json').read_text())['annotations']
    with pytest.raises(FileExistsError):
        generate(tmp_path/'first', references, CLASSES, **config)
    with pytest.raises(ValueError, match='byte budget'):
        generate(tmp_path/'over', references, CLASSES, **config, max_bytes=1)
    monkeypatch.setenv('AUTOLEARN_MAX_SAMPLES', '3')
    with pytest.raises(ValueError, match='configured limits'):
        generate(tmp_path/'over2', references, CLASSES, **config)
    with pytest.raises(ValueError, match='reviewed'):
        generate(tmp_path/'unapproved', [dict(references[0], status='REJECTED')], CLASSES, count=1)


@pytest.mark.parametrize('body', [
    '2 .5 .5 0 1', '2 .5 .5 nan 1', '2 .1 .2 .6 .1', '8 .5 .5 .5 .5',
    '1 .5 .5 .5 .5\n3 .5 .5 .5 .5', '1 .5 .5 .5 .5\n1 .5 .5 .5 .5',
])
def test_invalid_annotations(body):
    with pytest.raises(ValueError):
        verify_labels(body, CLASSES)


@pytest.mark.parametrize('changes', [
    {'complete': False}, {'kind': 'pseudo'}, {'revision': ''}, {'source_project': 'pilot'},
    {'expected_count': 2}, {'expected_class_counts': {'0': 1}}, {'source_sha256': 'xyz'}, {'source_project': 'building_test'},
    {'image': '../outside.png'}, {'unknown_boxes': [[1, 1, 500, 500]]},
])
def test_untrusted_validation_and_atomic_rollback(workspace, spec, changes):
    spec['samples'][0].update(changes)
    with pytest.raises(ValueError):
        register(workspace, spec)
    with transaction(workspace) as db:
        assert not items(db, 'corpora') and not items(db, 'split_assignment')
    assert not list((workspace/'corpora').iterdir())


def test_scope_and_protected_manifest(workspace, spec):
    spec['authorized_for']['tenant'] = 'other'
    with pytest.raises(ValueError, match='authorization'):
        register(workspace, spec)
    spec['authorized_for']['tenant'] = 'tenant'
    entry = register(workspace, spec)
    assert not entry['verified'] and entry['warnings']
    path, saved, _ = load_corpus(workspace, entry['id'])
    row = saved['samples'][0]
    with transaction(workspace) as db:
        assert get(db, 'split_assignment', 'source:' + row['sha256'])['split'] == 'val'
    (path / row['label']).write_text('')
    with pytest.raises(ValueError, match='changed'):
        read_sample(path, row, CLASSES)
    (path / 'manifest.json').write_text('{}')
    with pytest.raises(ValueError, match='manifest'):
        load_corpus(workspace, entry['id'])


def test_revision_leakage_and_visual_duplicate_across_versions(workspace, spec):
    register(workspace, spec)
    current = spec['samples'][0]
    other = sample(workspace.parent, 25)
    spec['samples'][0] = dict(other, revision='B', source_project=current['source_project'])
    with pytest.raises(ValueError, match='crosses split'):
        register(workspace, spec)
    path = workspace.parent / current['image']
    with Image.open(path) as im:
        im.putpixel((5, 7), 15)
        im.save(workspace.parent / 'altered.png')
    spec['samples'][0] = dict(current, image='altered.png', source_project='other', split='train',
                              source_sha256='f'*64)
    with pytest.raises(ValueError, match='crosses split'):
        register(workspace, spec)


def test_isolated_run_replay_and_source_fractions(workspace, references, spec):
    spec['samples'] += [sample(workspace.parent, 25), sample(workspace.parent, 45)]
    old = register(workspace, spec)
    spec['samples'] = spec['samples'][:2] + [sample(workspace.parent, 85, kind='pseudo')]
    entry = register(workspace, spec)
    meta = dataset(workspace, references)
    view = workspace / 'run'
    report = prepare_run(workspace, meta, entry['id'], view, dict(replay_limit=1, synthetic_fraction=0))
    assert report == dict(counts={'verified': 1, 'val': 1}, replay=1)
    assert 'test' not in yaml.safe_load((view / 'data.yaml').read_text())
    assert not (view / 'images/test').exists()
    assert len(list((view / 'images/train').glob('*'))) == 1
    assert next((view / 'images/train').iterdir()).name.startswith('replay_')
    report = prepare_run(workspace, meta, entry['id'], workspace/'second', dict(verified_fraction=0, pseudo_fraction=1))
    assert report == dict(counts={'synthetic': 5, 'pseudo': 1, 'val': 1}, replay=0)
    excluded = prepare_run(workspace, meta, entry['id'], workspace/'empty', dict(replay_corpora=[]))
    assert excluded['replay'] == 0
    exact = dict(replay_corpora=[old['id']], replay_limit=1, synthetic_fraction=0)
    assert prepare_run(workspace, meta, entry['id'], view, exact)['replay'] == 1
    (workspace / 'generated/labels/train/0000000.txt').write_text('tampered')
    with pytest.raises(ValueError, match='changed'):
        prepare_run(workspace, meta, entry['id'], workspace/'third', {})


def test_unique_matching_ap_and_counting():
    a = dict(class_id=0, bbox=[1, 1, 4, 4])
    b = dict(class_id=1, bbox=[8, 8, 12, 12])
    unknown = dict(class_id=None, bbox=[15, 15, 20, 20])
    truth = {'a': [a, b, unknown], 'b': [a]}
    preds = {'a': [dict(a, score=.9), dict(a, score=.8), dict(b, class_id=0, score=.7),
                   dict(unknown, class_id=1, score=.2)], 'b': [dict(a, score=.6)]}
    result = evaluate(truth, preds, ['A', 'B'])
    assert (result['tp'], result['fp'], result['fn']) == (2, 2, 1)
    assert result['per_class']['0']['ap50'] == pytest.approx((51 + 50 * .5) / 101)
    assert result['map50_95'] == pytest.approx(result['per_class']['0']['ap50'] / 2)
    assert result['count_wape'] == 1 and result['count_mae'] == .75
    assert result['unknown_rejection_rate'] == 1
    assert result['confusion_matrix'] == [[2, 0, 0], [1, 0, 0], [0, 0, 1], [1, 0, 0]]
    assert evaluate(truth, preds, ['A', 'B'], confidence=.1)['unknown_rejection_rate'] == 0


def test_iou_thresholds_and_absent_ground_truth():
    truth = {1: [dict(class_id=0, bbox=[0, 0, 10, 10])]}
    pred = {1: [dict(class_id=0, bbox=[0, 0, 5, 10], score=.8)]}
    metrics = evaluate(truth, pred, ['A'])
    assert metrics['map50'] == 1 and metrics['map50_95'] == pytest.approx(.1)
    assert evaluate({1: []}, pred, ['A'])['count_wape'] is None
    assert evaluate(truth, {1: []}, ['A'])['map50'] == 0
    with pytest.raises(ValueError):
        evaluate(truth, {}, ['A'])


BASELINE = dict(verified=True, corpus_id='holdout', manifest_sha256='e'*64, images=50, split='val',
                model_sha256='a'*64, confidence=.25, image_size=1024, count_wape=.05, map50=.9,
                map50_95=.68, precision=.91, recall=.9, unknown_rejection_rate=.8,
                per_class={'0': dict(name='A', support=50, recall=.9, ap50=.9, ap50_95=.68)})


def test_comparison_requires_same_real_corpus_and_no_regression(tmp_path):
    baseline = BASELINE
    candidate = dict(baseline, model_sha256='b'*64, map50_95=.70)
    decision = compare(baseline, candidate)
    assert decision['eligible'] and decision['decision'] == 'champion'
    # count_wape=.06 used to fail here; it is now within the 1-point tolerance (see below).
    for change in (dict(verified=False), dict(split='test'), dict(corpus_id='other'),
                   dict(map50_95=.681), dict(count_wape=.065), dict(map50=float('nan')),
                   dict(precision=.5), dict(model_sha256='a'*64), dict(unknown_rejection_rate=.1),
                   dict(per_class={'0': dict(baseline['per_class']['0'], recall=.84)})):
        assert not compare(baseline, dict(candidate, **change), critical=['A'])['eligible']
    assert not compare({}, candidate)['eligible']
    # A class below the support floor no longer vetoes on its own, unless it is critical.
    worse = dict(candidate, per_class={'0': dict(baseline['per_class']['0'], recall=.84)})
    assert compare(baseline, worse, min_support=51)['eligible']
    assert not compare(baseline, worse, min_support=51, critical=[0])['eligible']
    with pytest.raises(ValueError, match='local checkpoint'):
        benchmark(tmp_path, 'holdout', tmp_path / 'missing.pt')


def test_comparison_tolerates_validation_noise():
    candidate = dict(BASELINE, model_sha256='b'*64, map50_95=.70)
    # Aggregates may move by up to one point; the primary metric must still improve.
    for change in (dict(precision=.901), dict(recall=.891), dict(map50=.891), dict(count_wape=.059),
                   dict(unknown_rejection_rate=.791)):
        assert compare(BASELINE, dict(candidate, **change))['eligible'], change
    assert not compare(BASELINE, dict(candidate, recall=.88))['eligible']
    assert not compare(BASELINE, dict(candidate, map50_95=.684))['eligible']
    assert compare(BASELINE, dict(candidate, recall=.88), tolerance=.03)['eligible']

    def classes(**rows):
        return {k: dict(name=k, support=s, recall=r, ap50=r, ap50_95=r) for k, (s, r) in rows.items()}

    old = dict(BASELINE, per_class=classes(**{'0': (100, .9), '1': (8, .9), '2': (0, None)}))
    # Per-class tolerance is max(2 points, 1/support): 2 points at 100 instances.
    assert compare(old, dict(candidate, per_class=classes(**{'0': (100, .885), '1': (8, .5), '2': (0, None)}))
                   )['eligible']
    assert not compare(old, dict(candidate, per_class=classes(**{'0': (100, .87), '1': (8, .9), '2': (0, None)}))
                       )['eligible']
    # Only critical classes are checked when configured, at any support: 1/8 here.
    rare = classes(**{'0': (100, .5), '1': (8, .776), '2': (0, None)})
    assert compare(old, dict(candidate, per_class=rare), critical=['1'])['eligible']
    rare['1'] = dict(rare['1'], recall=.77)
    decision = compare(old, dict(candidate, per_class=rare), critical=['1'])
    assert decision['reasons'] == ['Critical class regression 1']
    # A critical class without validation instances cannot be protected.
    decision = compare(old, dict(candidate, per_class=old['per_class']), critical=[2])
    assert decision['reasons'] == ['No validation support for critical class 2']


def test_first_model_gate():
    report = dict(BASELINE, model_sha256='b'*64, precision=.7, recall=.6,
                  per_class={'0': dict(name='A', support=30, recall=.6, ap50=.7, ap50_95=.5),
                             '1': dict(name='B', support=0, recall=None, ap50=None, ap50_95=None)})
    decision = bootstrap(report)
    assert decision == dict(eligible=True, decision='bootstrap', reasons=[])
    for change in (dict(verified=False), dict(split='test'), dict(precision=.59), dict(recall=.49),
                   dict(map50=float('nan')), dict(model_sha256='short')):
        assert not bootstrap(dict(report, **change))['eligible'], change
    assert bootstrap(report, min_support=31)['reasons'] == [
        'Insufficient validation support (30 of 31 instances)']
    assert not bootstrap(report, min_precision=.8)['eligible']
    assert bootstrap(report, critical=['A'])['eligible']
    assert bootstrap(report, critical=['B'])['reasons'] == ['No validation support for critical class 1']
    low = dict(report, per_class=dict(report['per_class'], **{'0': dict(report['per_class']['0'], recall=.4)}))
    assert not bootstrap(low, critical=[0])['eligible'] and bootstrap(low)['eligible']
    assert not bootstrap({})['eligible']


def test_procedural_export_baseline(tmp_path):
    """Exercise the initial 1024 px setting without model weights or external files."""
    import time

    refs = []
    for cid in range(2):
        image = Image.new('L', (56, 56), 255)
        ink = ImageDraw.Draw(image)
        if cid:
            ink.ellipse((7, 7, 49, 49), outline=0, width=3)
            for x in (23, 33):
                ink.line((x, 3, x, 53), fill=0, width=2)
        else:
            ink.rectangle((7, 7, 49, 49), outline=0, width=3)
            ink.line((7, 7, 49, 49), fill=0, width=2)
        path = tmp_path / f'{cid}.png'
        image.save(path)
        refs.append(dict(id=f'fixture_{cid}', drawing_id='procedural', raster_path=path,
                         class_id=cid, status='APPROVED'))
    output = tmp_path / 'set'
    start = time.perf_counter()
    meta = generate(output, refs, ['Panelboard', 'Duplex receptacle'], count=100, size=1024, seed=42)
    duration = time.perf_counter() - start
    used = sum(p.stat().st_size for p in output.rglob('*') if p.is_file())
    with (output / 'manifest.jsonl').open(encoding='utf8') as rows:
        count = sum(len(read_sample(output, json.loads(line), meta['names'])[1]) for line in rows)
    coco = json.loads((output / 'annotations.json').read_text(encoding='utf8'))
    assert len(coco['images']) == 100
    assert count == len(coco['annotations']) == sum(meta['distribution'].values())
    assert 0 < meta['negatives'] < 100
    print(json.dumps(dict(meta, bytes=used, elapsed_seconds=duration, boxes=count)))
