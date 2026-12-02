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
