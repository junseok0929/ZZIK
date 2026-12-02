import io

import pytest
from PIL import Image

from backend.app.image_service import ImageError, render_cache_key, render_image


def sample():
    image = Image.new('RGB', (64, 48), (205, 160, 135))  # skin-coloured
    out = io.BytesIO(); image.save(out, 'JPEG'); return out.getvalue()


def test_no_adjustment_keeps_old_output_and_cache_key():
    data = sample()
    assert render_image(data, adjust={'warmth': 0, 'face_slim': 0}) == render_image(data)
    assert render_cache_key('h', 1, 1, None, {'skin_tone': 0}) == render_cache_key('h', 1, 1, None)
    assert render_cache_key('h', 1, 1, None, {'skin_tone': .5}) != render_cache_key('h', 1, 1, None)


def test_warmth_and_skin_tone_change_colours():
    data = sample()
    plain = Image.open(io.BytesIO(render_image(data))).getpixel((32, 24))
    warm = Image.open(io.BytesIO(render_image(data, adjust={'warmth': 1}))).getpixel((32, 24))
    bright = Image.open(io.BytesIO(render_image(data, adjust={'skin_tone': 1}))).getpixel((32, 24))
    assert warm[0] > plain[0] and warm[2] < plain[2]
    assert sum(bright) > sum(plain)


def test_out_of_range_adjustment_is_rejected():
    with pytest.raises(ImageError):
        render_image(sample(), adjust={'face_slim': 2})


def test_public_ip_only_on_aws_and_published_to_storage(monkeypatch):
    from backend.app import server_info
    monkeypatch.setattr(server_info.settings, 'storage_backend', 'local')
    assert server_info.public_ip() is None
    monkeypatch.setattr(server_info.settings, 'storage_backend', 's3')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *_): return False
    monkeypatch.setattr(server_info.urllib.request, 'urlopen',
                        lambda request, timeout: Response(b'token' if request.full_url.endswith('/token') else b'3.4.5.6'))
    assert server_info.public_ip() == '3.4.5.6'
    saved = {}
    server_info.publish(type('S', (), {'put': lambda self, key, data, kind: saved.update({key: data})})(), '3.4.5.6')
    assert b'http://3.4.5.6/api/internal/analysis-results' in saved['system/server.json']
