"""Lambda(Claude) 분석 모드: 내부 결과 API, worker 비활성, 재분석 재트리거, Lambda 핸들러."""
import importlib.util
import io
import json
import sys
import types
from pathlib import Path

import pytest
from sqlalchemy import select

from backend.app import main, worker
from backend.app.config import settings
from backend.app.models import AnalysisJob, AnalysisRun, Photo
from backend.tests.test_api_integration import api, post_photo  # noqa: F401  (fixture 재사용)

TOKEN = 'test-internal-token'


@pytest.fixture
def lambda_mode(api, monkeypatch):
    monkeypatch.setattr(settings, 'face_analysis_provider', 'lambda')
    monkeypatch.setattr(settings, 'internal_api_token', TOKEN)
    return api


def display_key(photo):
    return f"moacut/albums/{photo['album_id']}/photos/{photo['id']}/display.jpg"


def send(client, payload, token=TOKEN):
    return client.post('/api/internal/analysis-results', json=payload, headers={'X-Internal-Token': token})


def test_result_is_saved_and_filters_use_people_count(lambda_mode):
    owner, member, outsider, album, samples, factory, storage = lambda_mode
    photo = post_photo(owner, album, samples, 'landscape')
    assert worker.process_one() is False  # worker never claims jobs in Lambda mode
    response = send(outsider, {'key': display_key(photo), 'scene': '바다', 'tags': ['바다', '모래', ' '],
                                'people_count': 2, 'model': 'claude-test', 'elapsed_ms': 900})
    assert response.status_code == 200, response.text
    detail = owner.get(f"/api/photos/{photo['id']}").json()
    assert detail['analysis_status'] == 'completed' and detail['analysis_provider'] == 'claude'
    assert detail['tags'] == ['바다', '모래'] and detail['face_count'] == 2 and detail['people'] == []
    group = owner.get(f"/api/albums/{album['id']}/photos?filter=group").json()
    assert [item['id'] for item in group['items']] == [photo['id']]
    assert owner.get(f"/api/albums/{album['id']}/photos?filter=review").json()['total'] == 0
    with factory() as db:
        assert db.scalar(select(AnalysisJob).where(AnalysisJob.photo_id == photo['id'])).status == 'completed'
        assert db.scalar(select(AnalysisRun).where(AnalysisRun.photo_id == photo['id'])).provider == 'claude'


def test_token_key_and_missing_photo_are_rejected(lambda_mode, monkeypatch):
    owner, _, _, album, samples, _, _ = lambda_mode
    photo = post_photo(owner, album, samples, 'landscape')
    assert send(owner, {'key': display_key(photo)}, token='wrong').status_code == 401
    assert send(owner, {'key': f"albums/{album['id']}/photos/{photo['id']}/original"}).status_code == 422
    missing = dict(photo, id='00000000-0000-0000-0000-000000000000')
    assert send(owner, {'key': display_key(missing)}).status_code == 404
    monkeypatch.setattr(settings, 'internal_api_token', '')
    assert send(owner, {'key': display_key(photo)}).status_code == 404


def test_failure_then_reanalyze_retriggers_s3(lambda_mode, monkeypatch):
    owner, _, _, album, samples, _, storage = lambda_mode
    photo = post_photo(owner, album, samples, 'landscape')
    assert send(owner, {'key': display_key(photo), 'error': 'CLAUDE_ANALYSIS_FAILED: HTTPError'}).status_code == 200
    assert owner.get(f"/api/photos/{photo['id']}").json()['analysis_status'] == 'failed'
    touched = []
    monkeypatch.setattr(storage, 'retrigger', touched.append, raising=False)
    response = owner.post(f"/api/photos/{photo['id']}/reanalyze")
    assert response.status_code == 200, response.text
    assert touched == [f"albums/{album['id']}/photos/{photo['id']}/display.jpg"]
    assert send(owner, {'key': display_key(photo), 'scene': '산', 'people_count': 0}).status_code == 200
    assert owner.get(f"/api/photos/{photo['id']}").json()['analysis_status'] == 'completed'


def test_person_reference_does_not_need_face_detection(lambda_mode):
    owner, _, _, album, samples, _, _ = lambda_mode
    response = owner.post(f"/api/albums/{album['id']}/people", data={'name': '나', 'user_id': owner.user['id']},
                          files={'file': ('me.png', samples['landscape'], 'image/png')})
    assert response.status_code == 201, response.text


FACES = [{'box': {'left': 0.1, 'top': 0.2, 'width': 0.2, 'height': 0.3}, 'description': '왼쪽, 빨간 모자'},
         {'box': {'left': 0.6, 'top': 0.25, 'width': 0.15, 'height': 0.2}, 'description': '오른쪽'}]


def analyzed_photo(client, album, samples, kind='landscape'):
    photo = post_photo(client, album, samples, kind)
    response = send(client, {'key': display_key(photo), 'scene': '바다', 'people_count': 1, 'people': FACES})
    assert response.status_code == 200, response.text
    return photo


def test_claude_faces_are_saved_as_unknown(lambda_mode):
    owner, _, _, album, samples, _, _ = lambda_mode
    photo = analyzed_photo(owner, album, samples)
    detail = owner.get(f"/api/photos/{photo['id']}").json()
    assert detail['face_count'] == 2 and detail['unknown_faces'] == 2
    assert [f['description'] for f in detail['faces']] == ['왼쪽, 빨간 모자', '오른쪽']
    assert all(f['person_id'] is None for f in detail['faces'])
    assert owner.get(f"/api/albums/{album['id']}/photos?filter=review").json()['total'] == 1


def test_who_is_this_new_name_existing_person_and_not_a_person(lambda_mode):
    owner, member, outsider, album, samples, _, _ = lambda_mode
    photo = analyzed_photo(owner, album, samples)
    url = f"/api/photos/{photo['id']}/faces"
    created = member.post(f'{url}/0', json={'name': ' 민지 '})
    assert created.status_code == 200, created.text
    body = created.json()
    minji = next(p for p in body['people'] if p['name'] == '민지')
    assert body['faces'][0]['person_id'] == minji['id'] and body['unknown_faces'] == 1
    assert member.get(minji['reference_url']).status_code in (200, 307)
    people = owner.get(f"/api/albums/{album['id']}/people").json()['items']
    assert [p['name'] for p in people] == ['민지']
    # second face: not a person -> nothing left to confirm
    ignored = owner.post(f'{url}/1', json={'ignore': True}).json()
    assert ignored['unknown_faces'] == 0 and ignored['faces'][1]['ignored'] is True
    assert owner.get(f"/api/albums/{album['id']}/photos?filter=review").json()['total'] == 0
    # same person in another photo, picked from the list
    other = analyzed_photo(owner, album, samples, 'group')
    picked = owner.post(f"/api/photos/{other['id']}/faces/1", json={'person_id': minji['id']}).json()
    assert picked['faces'][1]['person_id'] == minji['id'] and [p['id'] for p in picked['people']] == [minji['id']]
    # reassigning drops the old face link
    moved = owner.post(f"/api/photos/{other['id']}/faces/1", json={'ignore': True}).json()
    assert moved['people'] == [] and moved['unknown_faces'] == 1


def test_picking_person_already_on_another_face_moves_them(lambda_mode):
    owner, _, _, album, samples, _, _ = lambda_mode
    photo = analyzed_photo(owner, album, samples)
    url = f"/api/photos/{photo['id']}/faces"
    minji = owner.post(f'{url}/0', json={'name': '민지'}).json()['faces'][0]['person_id']
    moved = owner.post(f'{url}/1', json={'person_id': minji})
    assert moved.status_code == 200, moved.text
    body = moved.json()
    assert body['faces'][1]['person_id'] == minji and body['faces'][0]['person_id'] is None
    assert body['unknown_faces'] == 1 and [p['id'] for p in body['people']] == [minji]


def test_who_is_this_rejects_bad_requests(lambda_mode):
    owner, _, outsider, album, samples, _, _ = lambda_mode
    photo = analyzed_photo(owner, album, samples)
    url = f"/api/photos/{photo['id']}/faces"
    assert owner.post(f'{url}/0', json={}).status_code == 422
    assert owner.post(f'{url}/0', json={'name': '가', 'ignore': True}).status_code == 422
    assert owner.post(f'{url}/0', json={'person_id': 'nope'}).status_code == 422
    assert owner.post(f'{url}/5', json={'ignore': True}).status_code == 404
    assert outsider.post(f'{url}/0', json={'ignore': True}).status_code in (403, 404)


def test_parse_people_clamps_and_drops_bad_boxes(monkeypatch):
    handler = load_handler(monkeypatch)
    text = json.dumps({'scene': '바다', 'people_count': 1, 'people': [
        {'box': [0.9, -0.1, 0.5, 0.3], 'description': '오른쪽 끝'},
        {'box': [0.2, 0.2, 0, 0.1]}, {'box': 'x'}, 'nope', {'box': [0.1, 0.1, 0.1]}]})
    result = handler.parse_result(text)
    assert result['people'] == [{'box': {'left': 0.9, 'top': 0.0, 'width': 0.1, 'height': 0.3},
                                 'description': '오른쪽 끝', 'eyes_open': None}]
    assert result['people_count'] == 1


# --- Lambda handler -----------------------------------------------------------------

def load_handler(monkeypatch):
    fake_boto3 = types.SimpleNamespace(client=lambda *_a, **_k: types.SimpleNamespace(
        get_object=lambda **_: {'Body': io.BytesIO(b'jpeg-bytes')}))
    monkeypatch.setitem(sys.modules, 'boto3', fake_boto3)
    path = Path(__file__).resolve().parents[2] / 'lambda' / 'analyze_photo' / 'handler.py'
    spec = importlib.util.spec_from_file_location('analyze_handler', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, value in {'CLAUDE_API_KEY': 'k', 'RESULT_URL': 'http://ec2/api/internal/analysis-results',
                        'INTERNAL_API_TOKEN': TOKEN}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(module.time, 'sleep', lambda _s: None)
    return module


class FakeResponse(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *_): return False


def event(key):
    return {'Records': [{'s3': {'bucket': {'name': 'b'}, 'object': {'key': key}}}]}


def test_handler_calls_claude_and_retries_until_photo_exists(monkeypatch):
    handler = load_handler(monkeypatch)
    calls = []

    def fake_urlopen(request, timeout):
        body = json.loads(request.data)
        calls.append((request.full_url, body, dict(request.header_items())))
        if request.full_url == handler.CLAUDE_URL:
            text = '결과입니다 {"scene": "바다", "tags": ["바다", "파도"], "people_count": 3}'
            return FakeResponse(json.dumps({'model': 'claude-x', 'content': [{'type': 'text', 'text': text}]}).encode())
        if sum(url != handler.CLAUDE_URL for url, *_ in calls) == 1:
            raise handler.urllib.error.HTTPError(request.full_url, 404, 'not yet', {}, None)
        return FakeResponse(b'{"status": "completed"}')

    monkeypatch.setattr(handler.urllib.request, 'urlopen', fake_urlopen)
    monkeypatch.setenv('CLAUDE_TEMPERATURE', '0')  # left over in old deployments; must be ignored
    handler.lambda_handler(event('moacut/albums/a1/photos/p1/display.jpg'), None)
    claude = calls[0]
    assert claude[1]['output_config']['format']['type'] == 'json_schema'
    assert 'temperature' not in claude[1] and claude[1]['messages'][0]['content'][0]['type'] == 'image'
    assert claude[2]['X-api-key'] == 'k'
    results = [body for url, body, _ in calls if url != handler.CLAUDE_URL]
    assert len(results) == 2  # 404 한 번 뒤 재시도
    assert results[-1] | {} == {'key': 'moacut/albums/a1/photos/p1/display.jpg', 'scene': '바다',
                                'tags': ['바다', '파도'], 'people_count': 3, 'people': [], 'model': 'claude-x',
                                'elapsed_ms': results[-1]['elapsed_ms']}


def test_handler_reports_claude_failure_and_skips_other_keys(monkeypatch):
    handler = load_handler(monkeypatch)
    posted = []

    def fake_urlopen(request, timeout):
        if request.full_url == handler.CLAUDE_URL:
            body = io.BytesIO(b'{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}')
            raise handler.urllib.error.HTTPError(request.full_url, 529, 'overloaded', {}, body)
        posted.append(json.loads(request.data))
        return FakeResponse(b'{}')

    monkeypatch.setattr(handler.urllib.request, 'urlopen', fake_urlopen)
    handler.lambda_handler(event('moacut/albums/a1/photos/p1/original'), None)
    assert posted == []
    handler.lambda_handler(event('moacut/albums/a1/photos/p1/display.jpg'), None)
    assert posted[0]['error'] == 'CLAUDE_ANALYSIS_FAILED: HTTP 529 overloaded_error: Overloaded'


def test_reanalyze_completed_photo_keeps_answers(lambda_mode, monkeypatch):
    owner, _, _, album, samples, _, storage = lambda_mode
    photo = analyzed_photo(owner, album, samples)
    url = f"/api/photos/{photo['id']}"
    minji = owner.post(f'{url}/faces/0', json={'name': '민지'}).json()['faces'][0]['person_id']
    owner.post(f'{url}/faces/1', json={'ignore': True})
    touched = []
    monkeypatch.setattr(storage, 'retrigger', touched.append, raising=False)
    response = owner.post(f'{url}/reanalyze')
    assert response.status_code == 200, response.text
    assert response.json()['analysis_status'] == 'pending' and len(touched) == 1
    assert owner.post(f'{url}/reanalyze').json()['code'] == 'ANALYSIS_ALREADY_QUEUED'
    moved = [{'box': {'left': 0.11, 'top': 0.21, 'width': 0.2, 'height': 0.3}, 'description': '왼쪽'},
             {'box': {'left': 0.4, 'top': 0.5, 'width': 0.1, 'height': 0.1}, 'description': '새 얼굴'}]
    assert send(owner, {'key': display_key(photo), 'scene': '바다', 'people_count': 2, 'people': moved}).status_code == 200
    detail = owner.get(url).json()
    assert detail['analysis_status'] == 'completed'
    assert [f['person_id'] for f in detail['faces']] == [minji, None]
    assert detail['unknown_faces'] == 1
    assert [p['id'] for p in detail['people']] == [minji]


def test_reanalyze_drops_face_link_when_face_is_gone(lambda_mode):
    owner, _, _, album, samples, _, _ = lambda_mode
    photo = analyzed_photo(owner, album, samples)
    url = f"/api/photos/{photo['id']}"
    owner.post(f'{url}/faces/0', json={'name': '민지'})
    assert owner.post(f'{url}/reanalyze').status_code == 200
    assert send(owner, {'key': display_key(photo), 'scene': '바다', 'people_count': 0, 'people': []}).status_code == 200
    assert owner.get(url).json()['people'] == []


# --- On-server face matching (OpenCV vectors are faked here; test_faces.py runs the real models) ---

def unit(*pairs):
    vector = [0.0] * 128
    for index, value in pairs:
        vector[index] = value
    norm = sum(x * x for x in vector) ** .5
    return [x / norm for x in vector]


MINJI = unit((0, 1))
MINJI_AGAIN = unit((0, 1), (1, .3))      # cos 0.96 -> assigned automatically
MAYBE_MINJI = unit((0, .35), (2, .94))   # cos 0.35 -> only suggested
STRANGER = unit((3, 1))


@pytest.fixture
def fake_vectors(monkeypatch):
    queue = []
    monkeypatch.setattr(main.face_ai, 'available', lambda: True)
    def analyze(data, boxes, find_extra=True):
        item = queue.pop(0) if queue else [None] * len(boxes)
        if isinstance(item, dict):  # {'faces': [...], 'extra': [...]} for tests of OpenCV-found faces
            return item
        return {'faces': [{'emb': v, 'px': 120, 'sharpness': 80.0} if v else None for v in item], 'extra': []}
    monkeypatch.setattr(main.face_ai, 'analyze_photo', analyze)
    monkeypatch.setattr(main.face_ai, 'embed_largest', lambda data: None)
    return queue


def photo_with_faces(client, album, samples, kind, vectors, fake_vectors):
    fake_vectors.append(vectors)
    photo = post_photo(client, album, samples, kind)
    people = FACES[:len(vectors)]
    response = send(client, {'key': display_key(photo), 'scene': '바다', 'people_count': len(people), 'people': people})
    assert response.status_code == 200, response.text
    return f"/api/photos/{photo['id']}"


def test_named_face_is_found_in_later_and_earlier_photos(lambda_mode, fake_vectors):
    owner, _, _, album, samples, _, _ = lambda_mode
    earlier = photo_with_faces(owner, album, samples, 'unknown', [MINJI_AGAIN], fake_vectors)
    first = photo_with_faces(owner, album, samples, 'landscape', [MINJI, STRANGER], fake_vectors)
    assert 'embedding' not in owner.get(first).json()['faces'][0]  # vectors never leave the server
    labeled = owner.post(f'{first}/faces/0', json={'name': '민지'}).json()
    minji = labeled['faces'][0]['person_id']
    assert labeled['matched_photos'] == 1 and labeled['faces'][1]['person_id'] is None
    # The photo uploaded before the name was given is filled in right away.
    back = owner.get(earlier).json()
    assert back['faces'][0]['person_id'] == minji and back['faces'][0]['source'] == 'auto'
    assert back['unknown_faces'] == 0 and [p['id'] for p in back['people']] == [minji]
    assert back['people'][0]['source'] == 'face_auto'
    # A photo uploaded afterwards is named during analysis; a weak match is only suggested.
    later = owner.get(photo_with_faces(owner, album, samples, 'group', [MINJI_AGAIN], fake_vectors)).json()
    assert later['faces'][0]['person_id'] == minji and later['unknown_faces'] == 0
    maybe = owner.get(photo_with_faces(owner, album, samples, 'a', [MAYBE_MINJI, STRANGER], fake_vectors)).json()
    assert maybe['faces'][0]['person_id'] is None and maybe['faces'][0]['suggested_person_id'] == minji
    assert maybe['unknown_faces'] == 2


def test_wrong_auto_match_can_be_fixed_and_switch_off_deletes_vectors(lambda_mode, fake_vectors):
    owner, member, _, album, samples, _, _ = lambda_mode
    first = photo_with_faces(owner, album, samples, 'landscape', [MINJI], fake_vectors)
    minji = owner.post(f'{first}/faces/0', json={'name': '민지'}).json()['faces'][0]['person_id']
    second = photo_with_faces(owner, album, samples, 'group', [MINJI_AGAIN], fake_vectors)
    assert owner.get(second).json()['faces'][0]['person_id'] == minji
    fixed = owner.post(f'{second}/faces/0', json={'name': '지수'}).json()
    assert fixed['faces'][0]['person_id'] != minji and [p['name'] for p in fixed['people']] == ['지수']
    assert member.patch(f"/api/albums/{album['id']}", json={'face_matching': False}).status_code == 403
    off = owner.patch(f"/api/albums/{album['id']}", json={'face_matching': False}).json()
    assert off['face_matching'] is False and all(p['face_samples'] == 0 for p in off['people'])
    third = owner.get(photo_with_faces(owner, album, samples, 'a', [MINJI_AGAIN], fake_vectors)).json()
    assert third['faces'][0]['person_id'] is None and 'suggested_person_id' not in third['faces'][0]


def test_reanalyze_selected_photos_skips_ones_in_progress(lambda_mode, monkeypatch):
    owner, _, outsider, album, samples, _, storage = lambda_mode
    done = analyzed_photo(owner, album, samples)
    failed = post_photo(owner, album, samples, 'group')
    assert send(owner, {'key': display_key(failed), 'error': 'CLAUDE_ANALYSIS_FAILED: HTTP 400'}).status_code == 200
    waiting = post_photo(owner, album, samples, 'a')
    touched = []
    monkeypatch.setattr(storage, 'retrigger', touched.append, raising=False)
    url = f"/api/albums/{album['id']}/reanalyze"
    ids = [done['id'], failed['id'], waiting['id'], 'not-in-this-album']
    assert outsider.post(url, json={'photo_ids': ids}).status_code in {403, 404}
    response = owner.post(url, json={'photo_ids': ids})
    assert response.status_code == 200, response.text
    assert response.json() == {'queued': 2, 'skipped': 2}
    assert sorted(touched) == sorted([display_key(done).removeprefix('moacut/'), display_key(failed).removeprefix('moacut/')])
    assert {owner.get(f"/api/photos/{p['id']}").json()['analysis_status'] for p in (done, failed)} == {'pending'}
    assert owner.post(url, json={'photo_ids': []}).status_code == 422


def test_handler_reports_cut_off_answer_clearly(monkeypatch):
    handler = load_handler(monkeypatch)
    posted = []

    def fake_urlopen(request, timeout):
        if request.full_url == handler.CLAUDE_URL:
            return FakeResponse(json.dumps({'stop_reason': 'max_tokens', 'content': [{'type': 'text', 'text': '{"scene": "바'}]}).encode())
        posted.append(json.loads(request.data))
        return FakeResponse(b'{}')

    monkeypatch.setattr(handler.urllib.request, 'urlopen', fake_urlopen)
    handler.lambda_handler(event('moacut/albums/a1/photos/p1/display.jpg'), None)
    assert posted[0]['error'] == 'CLAUDE_ANALYSIS_FAILED: Claude 응답이 너무 길어 중간에 끊겼어요.'


def test_handler_posts_to_address_published_by_server(monkeypatch):
    handler = load_handler(monkeypatch)
    objects = {'moacut/system/server.json': json.dumps({'result_url': 'http://1.2.3.4/api/internal/analysis-results'}).encode()}
    handler.s3 = types.SimpleNamespace(get_object=lambda Bucket, Key: {'Body': io.BytesIO(objects.get(Key, b'jpeg-bytes'))})
    urls = []

    def fake_urlopen(request, timeout):
        if request.full_url == handler.CLAUDE_URL:
            text = '{"scene": "바다", "tags": [], "people_count": 0, "people": []}'
            return FakeResponse(json.dumps({'content': [{'type': 'text', 'text': text}]}).encode())
        urls.append(request.full_url)
        return FakeResponse(b'{"status": "completed"}')

    monkeypatch.setattr(handler.urllib.request, 'urlopen', fake_urlopen)
    handler.lambda_handler(event('moacut/albums/a1/photos/p1/display.jpg'), None)
    assert urls == ['http://1.2.3.4/api/internal/analysis-results']
    # a malformed address in the file falls back to RESULT_URL
    objects['moacut/system/server.json'] = b'{"result_url": "http://evil/steal"}'
    handler.lambda_handler(event('moacut/albums/a1/photos/p1/display.jpg'), None)
    assert urls[-1] == 'http://ec2/api/internal/analysis-results'


# --- AI Best Pick in Lambda mode: quality at upload, eyes_open from Claude ------------------------

def burst_shot(noisy=False):
    """Two frames of the same moment: same picture, one with a little extra detail (sharper)."""
    from PIL import Image
    image = Image.new('RGB', (96, 64))
    for x in range(96):
        for y in range(64):
            image.putpixel((x, y), (40 + x * 2, 30 + y * 3, 120))
    if noisy:
        for i in range(0, 96, 3):
            image.putpixel((i, (i * 7) % 64), (150, 150, 150))  # detail, not blown-out white
    out = io.BytesIO(); image.save(out, 'PNG'); return out.getvalue()


def upload_bytes(client, album, name, data):
    response = client.post(f"/api/albums/{album['id']}/photos", data={'request_id': 'req-' + name},
                           files={'file': (name + '.png', data, 'image/png')})
    assert response.status_code == 201, response.text
    return response.json()


def set_photo(factory, photo_id, **values):
    with factory() as db:
        photo = db.get(Photo, photo_id)
        for key, value in values.items():
            setattr(photo, key, value)
        db.commit()


def face(eyes_open):
    return [{'box': {'left': .3, 'top': .2, 'width': .2, 'height': .3}, 'description': '가운데', 'eyes_open': eyes_open}]


def test_upload_fills_quality_in_lambda_mode(lambda_mode):
    owner, _, _, album, samples, _, _ = lambda_mode
    photo = post_photo(owner, album, samples, 'landscape')
    quality = owner.get(f"/api/photos/{photo['id']}").json()['quality']
    assert quality['perceptual_hash'] and 'sharpness' in quality and 'clipped_fraction' in quality
    assert not worker.process_one()  # nothing left for the worker in Lambda mode


def test_burst_is_grouped_and_closed_eyes_rank_lower(lambda_mode):
    from datetime import datetime, timedelta, timezone
    owner, _, _, album, _, factory, _ = lambda_mode
    sharp = upload_bytes(owner, album, 'burst-sharp', burst_shot(noisy=True))
    soft = upload_bytes(owner, album, 'burst-soft', burst_shot())
    other = upload_bytes(owner, album, 'later', burst_shot())  # same picture but 10 minutes later
    taken = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)
    set_photo(factory, sharp['id'], captured_at=taken)
    set_photo(factory, soft['id'], captured_at=taken + timedelta(seconds=60))
    set_photo(factory, other['id'], captured_at=taken + timedelta(minutes=10))
    for photo in (sharp, soft):
        assert send(owner, {'key': display_key(photo), 'people_count': 1, 'people': face(None)}).status_code == 200
    groups = owner.get(f"/api/albums/{album['id']}/recommendations").json()['groups']
    assert len(groups) == 1 and {p['id'] for p in groups[0]['photos']} == {sharp['id'], soft['id']}
    assert groups[0]['recommended_ids'] == [sharp['id']]  # sharper wins when nobody blinks
    # Claude says the person in the sharp frame blinked: the other frame is recommended instead.
    assert send(owner, {'key': display_key(sharp), 'people_count': 1, 'people': face(False)}).status_code == 200
    assert send(owner, {'key': display_key(soft), 'people_count': 1, 'people': face(True)}).status_code == 200
    assert owner.get(f"/api/photos/{sharp['id']}").json()['faces'][0]['eyes_open'] is False
    groups = owner.get(f"/api/albums/{album['id']}/recommendations").json()['groups']
    assert groups[0]['recommended_ids'] == [soft['id']]
    assert '눈 감은 사람이 적음' in groups[0]['reasons'][soft['id']]


def test_reanalysis_keeps_names_and_updates_eyes_open(lambda_mode):
    owner, _, _, album, samples, _, _ = lambda_mode
    photo = post_photo(owner, album, samples, 'landscape')
    assert send(owner, {'key': display_key(photo), 'people_count': 1, 'people': face(True)}).status_code == 200
    minji = owner.post(f"/api/photos/{photo['id']}/faces/0", json={'name': '민지'}).json()['faces'][0]['person_id']
    assert send(owner, {'key': display_key(photo), 'people_count': 1, 'people': face(False)}).status_code == 200
    saved = owner.get(f"/api/photos/{photo['id']}").json()['faces'][0]
    assert saved['person_id'] == minji and saved['eyes_open'] is False


def test_reanalyze_fills_missing_quality(lambda_mode):
    owner, _, _, album, samples, factory, _ = lambda_mode
    one = analyzed_photo(owner, album, samples, 'landscape')
    two = analyzed_photo(owner, album, samples, 'group')
    for photo in (one, two):  # photos uploaded before quality was computed at upload
        set_photo(factory, photo['id'], quality={})
    assert owner.post(f"/api/photos/{one['id']}/reanalyze").status_code == 200
    assert owner.get(f"/api/photos/{one['id']}").json()['quality']['perceptual_hash']
    assert owner.post(f"/api/albums/{album['id']}/reanalyze", json={'photo_ids': [two['id']]}).status_code == 200
    assert owner.get(f"/api/photos/{two['id']}").json()['quality']['perceptual_hash']


def test_backfill_script_counts_asks_and_fills(lambda_mode, monkeypatch, capsys):
    owner, _, _, album, samples, factory, _ = lambda_mode
    photo = post_photo(owner, album, samples, 'landscape')
    set_photo(factory, photo['id'], quality={})
    path = Path(__file__).resolve().parents[2] / 'scripts' / 'backfill_quality.py'
    spec = importlib.util.spec_from_file_location('backfill_quality', path)
    script = importlib.util.module_from_spec(spec); spec.loader.exec_module(script)
    monkeypatch.setattr(script, 'SessionLocal', factory)
    monkeypatch.setattr('builtins.input', lambda _prompt: 'n')
    assert script.main(['--album', album['id']]) == 0
    assert '총 1장' in capsys.readouterr().out and not owner.get(f"/api/photos/{photo['id']}").json()['quality']
    monkeypatch.setattr('builtins.input', lambda _prompt: 'y')
    assert script.main(['--album', album['id']]) == 0
    assert owner.get(f"/api/photos/{photo['id']}").json()['quality']['perceptual_hash']
    assert script.main(['--album', 'missing-album']) == 1


def test_handler_asks_for_eyes_open_and_passes_it_on(monkeypatch):
    handler = load_handler(monkeypatch)
    calls = []

    def fake_urlopen(request, timeout):
        body = json.loads(request.data)
        calls.append((request.full_url, body))
        if request.full_url == handler.CLAUDE_URL:
            text = json.dumps({'scene': '카페', 'tags': [], 'people_count': 2, 'people': [
                {'box': [.1, .1, .2, .3], 'description': '왼쪽', 'eyes_open': False},
                {'box': [.5, .1, .2, .3], 'description': '오른쪽', 'eyes_open': None}]})
            return FakeResponse(json.dumps({'content': [{'type': 'text', 'text': text}]}).encode())
        return FakeResponse(b'{"status": "completed"}')

    monkeypatch.setattr(handler.urllib.request, 'urlopen', fake_urlopen)
    handler.lambda_handler(event('moacut/albums/a1/photos/p1/display.jpg'), None)
    person = calls[0][1]['output_config']['format']['schema']['properties']['people']['items']
    assert 'eyes_open' in person['required']
    assert person['properties']['eyes_open'] == {'anyOf': [{'type': 'boolean'}, {'type': 'null'}]}
    posted = calls[-1][1]['people']
    assert [p['eyes_open'] for p in posted] == [False, None]
