"""Runs the real OpenCV face models when they are present (inside the backend image)."""
import io
from pathlib import Path

import pytest
from PIL import Image

from backend.app import faces

DEMO = Path(__file__).resolve().parents[2] / 'frontend/public/demo'
pytestmark = pytest.mark.skipif(not faces.available() or not DEMO.is_dir(), reason='face models not installed')


def test_same_face_matches_itself_and_vectors_are_unit_length():
    data = (DEMO / 'avatar-minji.jpg').read_bytes()
    vector = faces.embed_largest(data)
    assert vector and len(vector) == 128
    assert abs(faces.similarity(vector, vector) - 1) < 1e-3


def test_box_around_a_face_gives_a_vector_and_empty_area_gives_none():
    data = (DEMO / 'avatar-minji.jpg').read_bytes()
    out = io.BytesIO()
    Image.new('RGB', (400, 300), 'white').save(out, format='JPEG')
    whole = {'left': .2, 'top': .1, 'width': .6, 'height': .7}
    assert faces.embed_boxes(data, [whole])[0] is not None
    assert faces.embed_boxes(out.getvalue(), [whole]) == [None]


def test_best_match_picks_the_closest_person():
    minji = faces.embed_largest((DEMO / 'avatar-minji.jpg').read_bytes())
    jisu = faces.embed_largest((DEMO / 'avatar-jisu.jpg').read_bytes())
    assert faces.best_match(minji, {'jisu': [jisu], 'minji': [minji]})[0] == 'minji'


def test_whole_photo_scan_finds_faces_and_reports_size_and_sharpness(monkeypatch):
    monkeypatch.setattr(faces, 'EXTRA_MIN_PX', 10)  # the demo photos are small
    found = faces.analyze_photo((DEMO / 'photo-03.jpg').read_bytes(), [], find_extra=True)
    assert len(found['extra']) >= 3
    for extra in found['extra']:
        assert 0 <= extra['box']['left'] <= 1 and 0 < extra['box']['width'] <= 1 and extra['score'] >= faces.EXTRA_MIN_SCORE
        assert len(extra['info']['emb']) == 128 and extra['info']['px'] >= 10 and extra['info']['sharpness'] > 0


def test_small_faces_are_skipped_by_the_scan():
    found = faces.analyze_photo((DEMO / 'photo-03.jpg').read_bytes(), [], find_extra=True)
    assert all(extra['info']['px'] >= faces.EXTRA_MIN_PX for extra in found['extra'])


def test_very_large_original_is_read_at_half_size_but_reports_original_pixels():
    big = Image.open(DEMO / 'avatar-minji.jpg').convert('RGB').resize((4200, 4200), Image.Resampling.LANCZOS)
    out = io.BytesIO(); big.save(out, format='JPEG', quality=85)
    info = faces.analyze_photo(out.getvalue(), [{'left': .2, 'top': .1, 'width': .6, 'height': .7}], find_extra=False)['faces'][0]
    assert info is not None and info['px'] > 1000  # face width in the 4200px original, not the half-size copy
