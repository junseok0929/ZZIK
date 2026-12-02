"""Face matching accuracy: member feedback, 1st/2nd margin and top-3 rules, OpenCV-found faces,
sample quality and diversity, and the threshold evaluation script."""
import importlib.util
import types
from pathlib import Path

from sqlalchemy import select

from backend.app import faces as face_ai
from backend.app.models import FaceFeedback, Person, Photo
from backend.tests.test_api_integration import api, post_photo  # noqa: F401  (fixtures)
from backend.tests.test_lambda_analysis import (FACES, MAYBE_MINJI, MINJI, MINJI_AGAIN, display_key,  # noqa: F401
                                                fake_vectors, lambda_mode, photo_with_faces, send, unit)


def feedback(factory, album_id):
    with factory() as db:
        return [(r.kind, r.outcome, r.score, r.true_score)
                for r in db.scalars(select(FaceFeedback).where(FaceFeedback.album_id == album_id).order_by(FaceFeedback.created_at))]


def name(owner, url, index, **label):
    response = owner.post(f'{url}/faces/{index}', json=label)
    assert response.status_code == 200, response.text
    return response.json()


# --- 1. feedback -------------------------------------------------------------------------------

def test_answers_to_matches_are_recorded_as_scores_and_deleted_when_switched_off(lambda_mode, fake_vectors):
    owner, _, _, album, samples, factory, _ = lambda_mode
    first = photo_with_faces(owner, album, samples, 'landscape', [MINJI], fake_vectors)
    minji = name(owner, first, 0, name='민지')['faces'][0]['person_id']
    assert feedback(factory, album['id']) == []  # a brand-new person: nothing to compare with
    # auto match accepted ("맞아요")
    second = photo_with_faces(owner, album, samples, 'group', [MINJI_AGAIN], fake_vectors)
    assert owner.get(second).json()['faces'][0]['source'] == 'auto'
    name(owner, second, 0, person_id=minji)
    # suggestion rejected: it was someone new
    third = photo_with_faces(owner, album, samples, 'a', [MAYBE_MINJI], fake_vectors)
    assert owner.get(third).json()['faces'][0]['suggested_person_id'] == minji
    jisu = name(owner, third, 0, name='지수')['faces'][0]['person_id']
    # auto match removed from the photo's people
    fourth = photo_with_faces(owner, album, samples, 'b', [MINJI_AGAIN], fake_vectors)
    assert owner.put(f'{fourth}/people', json={'person_ids': []}).status_code == 200
    # auto match corrected to another known person
    fifth = photo_with_faces(owner, album, samples, 'unknown', [unit((0, 1), (1, .25))], fake_vectors)
    assert owner.get(fifth).json()['faces'][0]['person_id'] == minji
    name(owner, fifth, 0, person_id=jisu)
    # a face the server could not place, named by hand
    sixth = photo_with_faces(owner, album, samples, 'failure', [unit((0, .2), (5, 1))], fake_vectors)
    assert owner.get(sixth).json()['faces'][0].get('suggested_person_id') is None
    name(owner, sixth, 0, person_id=minji)
    rows = feedback(factory, album['id'])
    assert [(kind, outcome) for kind, outcome, *_ in rows] == [
        ('auto', 'accepted'), ('suggestion', 'rejected'), ('auto', 'excluded'), ('auto', 'corrected'), ('manual', 'named')]
    assert rows[0][2] > face_ai.AUTO_MATCH and rows[1][2] < face_ai.AUTO_MATCH
    assert rows[3][3] is not None and rows[4][2] is None and 0 < rows[4][3] < face_ai.SUGGEST_MATCH
    with factory() as db:  # only scores, never vectors
        assert {c.name for c in FaceFeedback.__table__.columns} == {
            'id', 'album_id', 'kind', 'outcome', 'score', 'top3', 'margin', 'true_score', 'created_at'}
    assert owner.patch(f"/api/albums/{album['id']}", json={'face_matching': False}).status_code == 200
    assert feedback(factory, album['id']) == []
    with factory() as db:
        for photo in db.scalars(select(Photo).where(Photo.album_id == album['id'])):
            assert not any({'embedding', 'match', 'face_quality'} & set(f) for f in photo.faces or [])


# --- 3. margin and top-3 rules -------------------------------------------------------------------

def test_close_second_person_only_gets_a_suggestion(lambda_mode, fake_vectors):
    owner, _, _, album, samples, _, _ = lambda_mode
    a, b = unit((10, 1)), unit((11, 1))
    first = photo_with_faces(owner, album, samples, 'landscape', [a, b], fake_vectors)
    alpha = name(owner, first, 0, name='알파')['faces'][0]['person_id']
    name(owner, first, 1, name='베타')
    between = owner.get(photo_with_faces(owner, album, samples, 'group', [unit((10, 1), (11, 1))], fake_vectors)).json()['faces'][0]
    assert between['person_id'] is None and between['suggested_person_id']
    assert between['match']['margin'] < face_ai.MARGIN and between['match']['score'] > face_ai.AUTO_MATCH
    clear = owner.get(photo_with_faces(owner, album, samples, 'a', [unit((10, 1), (11, .5))], fake_vectors)).json()['faces'][0]
    assert clear['person_id'] == alpha and clear['source'] == 'auto' and clear['match']['margin'] >= face_ai.MARGIN


def test_one_odd_sample_cannot_name_a_face_alone(lambda_mode, fake_vectors):
    owner, _, _, album, samples, _, _ = lambda_mode
    first = photo_with_faces(owner, album, samples, 'landscape', [unit((20, 1))], fake_vectors)
    alpha = name(owner, first, 0, name='알파')['faces'][0]['person_id']
    for kind, dim in (('group', 21), ('a', 22)):
        url = photo_with_faces(owner, album, samples, kind, [unit((dim, 1))], fake_vectors)
        name(owner, url, 0, person_id=alpha)
    face = owner.get(photo_with_faces(owner, album, samples, 'b', [unit((20, 1), (21, .05))], fake_vectors)).json()['faces'][0]
    assert face['match']['score'] > face_ai.AUTO_MATCH and face['match']['top3'] < face_ai.AUTO_MATCH
    assert face['person_id'] is None and face['suggested_person_id'] == alpha


# --- 4. faces OpenCV found that Claude missed ---------------------------------------------------

def test_opencv_faces_that_claude_missed_are_added_for_who_is_this(lambda_mode, fake_vectors):
    owner, _, _, album, samples, _, _ = lambda_mode
    info = {'emb': unit((30, 1)), 'px': 90, 'sharpness': 60.0}
    fake_vectors.append({'faces': [info], 'extra': [
        {'box': dict(FACES[0]['box'], left=.12), 'score': .95, 'info': info},          # same face as Claude's
        {'box': {'left': .8, 'top': .6, 'width': .08, 'height': .1}, 'score': .91, 'info': dict(info, emb=unit((31, 1)))}]})
    photo = post_photo(owner, album, samples, 'landscape')
    assert send(owner, {'key': display_key(photo), 'people_count': 1, 'people': FACES[:1]}).status_code == 200
    detail = owner.get(f"/api/photos/{photo['id']}").json()
    assert [f['source'] for f in detail['faces']] == ['claude', 'opencv']
    found = detail['faces'][1]
    assert found['detector'] == 'opencv' and found['description'] == '새로 찾은 얼굴' and found['detect_score'] == .91
    assert detail['unknown_faces'] == 2 and detail['face_count'] == 2
    assert all('embedding' not in f for f in detail['faces'])
    # it can be named like any other face, and keeps showing where it came from
    named = name(owner, f"/api/photos/{photo['id']}", 1, name='서연')['faces'][1]
    assert named['person_id'] and named['source'] == 'opencv'


def test_no_scan_when_face_matching_is_off(lambda_mode, fake_vectors):
    owner, _, _, album, samples, _, _ = lambda_mode
    assert owner.patch(f"/api/albums/{album['id']}", json={'face_matching': False}).status_code == 200
    fake_vectors.append({'faces': [], 'extra': [{'box': {'left': .5, 'top': .5, 'width': .1, 'height': .1}, 'score': .99,
                                                 'info': {'emb': unit((40, 1)), 'px': 80, 'sharpness': 50.0}}]})
    photo = post_photo(owner, album, samples, 'landscape')
    assert send(owner, {'key': display_key(photo), 'people_count': 0, 'people': []}).status_code == 200
    assert owner.get(f"/api/photos/{photo['id']}").json()['faces'] == []
    assert fake_vectors  # the face analysis was never called


# --- 5. sample quality and diversity -------------------------------------------------------------

def test_tiny_or_blurry_faces_are_not_kept_as_samples(lambda_mode, fake_vectors):
    owner, _, _, album, samples, factory, _ = lambda_mode
    for kind, quality in (('landscape', {'px': 20, 'sharpness': 80.0}), ('group', {'px': 120, 'sharpness': 3.0})):
        fake_vectors.append({'faces': [{'emb': MINJI, **quality}], 'extra': []})
        photo = post_photo(owner, album, samples, kind)
        assert send(owner, {'key': display_key(photo), 'people_count': 1, 'people': FACES[:1]}).status_code == 200
        person = name(owner, f"/api/photos/{photo['id']}", 0, name=f'인물-{kind}')['faces'][0]['person_id']
        with factory() as db:
            assert not db.get(Person, person).face_samples
    fake_vectors.append({'faces': [{'emb': MINJI, 'px': 120, 'sharpness': 80.0}], 'extra': []})
    photo = post_photo(owner, album, samples, 'a')
    assert send(owner, {'key': display_key(photo), 'people_count': 1, 'people': FACES[:1]}).status_code == 200
    person = name(owner, f"/api/photos/{photo['id']}", 0, name='선명')['faces'][0]['person_id']
    with factory() as db:
        assert len(db.get(Person, person).face_samples) == 1


def test_pruning_drops_near_duplicates_and_keeps_newest_and_reference():
    distinct = [{'photo_id': f'p{i}', 'face': 0, 'emb': unit((i, 1))} for i in range(29)]
    reference = {'photo_id': None, 'face': None, 'emb': unit((60, 1))}
    newest = {'photo_id': 'new', 'face': 0, 'emb': unit((5, 1), (6, .01))}  # almost the same as p5
    twin = {'photo_id': 'twin', 'face': 0, 'emb': unit((9, 1), (8, .01))}   # almost the same as p9
    kept = face_ai.prune_samples([newest] + distinct[:15] + [twin] + distinct[15:] + [reference], limit=30)
    ids = [s['photo_id'] for s in kept]
    assert len(kept) == 30 and ids[0] == 'new' and None in ids
    assert 'p5' not in ids and ('p9' in ids) != ('twin' in ids)  # one of each near-duplicate pair goes
    assert all(f'p{i}' in ids for i in range(29) if i not in (5, 9))


# --- 2. threshold evaluation script --------------------------------------------------------------

def load_script():
    path = Path(__file__).resolve().parents[2] / 'scripts' / 'evaluate_face_thresholds.py'
    spec = importlib.util.spec_from_file_location('evaluate_face_thresholds', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def row(kind, outcome, score=None, top3=None, margin=None, true_score=None):
    return types.SimpleNamespace(kind=kind, outcome=outcome, score=score, top3=top3, margin=margin, true_score=true_score)


def test_threshold_evaluation_counts_precision_and_recall():
    script = load_script()
    rows = [row('auto', 'accepted', .60, .55, .3, .60), row('auto', 'corrected', .45, .44, .2, .25),
            row('suggestion', 'accepted', .35, .35, .1, .35), row('suggestion', 'rejected', .32, .3, .05),
            row('manual', 'named', true_score=.28)]
    at_42 = script.evaluate(rows, .42, auto=True, margin=.05)
    assert (at_42['fired'], at_42['right']) == (2, 1) and at_42['precision'] == .5
    assert at_42['real'] == 4 and at_42['recall'] == .25
    at_50 = script.evaluate(rows, .50, auto=True, margin=.05)
    assert at_50['precision'] == 1 and at_50['recall'] == .25
    at_25 = script.evaluate(rows, .25, auto=False)
    # the hand-named face (0.28) would now have been suggested; the corrected one still went to the wrong person
    assert at_25['fired'] == 4 and at_25['recall'] == .75
    text = script.table(rows, .42, auto=True)
    assert '0.42' in text and '← 현재' in text and '0.20' in text and '0.60' in text


def test_threshold_script_reads_feedback_of_an_album(lambda_mode, fake_vectors, monkeypatch, capsys):
    owner, _, _, album, samples, factory, _ = lambda_mode
    script = load_script()
    monkeypatch.setattr(script, 'SessionLocal', factory)
    assert script.main(['--album', album['id']]) == 0
    assert '아직 얼굴 인식 기록이 없어요' in capsys.readouterr().out
    first = photo_with_faces(owner, album, samples, 'landscape', [MINJI], fake_vectors)
    minji = name(owner, first, 0, name='민지')['faces'][0]['person_id']
    second = photo_with_faces(owner, album, samples, 'group', [MINJI_AGAIN], fake_vectors)
    name(owner, second, 0, person_id=minji)
    assert script.main(['--album', album['id']]) == 0
    out = capsys.readouterr().out
    assert '기록 1건' in out and 'auto/accepted 1' in out and 'FACE_AUTO_MATCH=0.42' in out and 'FACE_SUGGEST_MATCH=0.3' in out
