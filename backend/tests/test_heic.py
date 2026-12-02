import io

import pillow_heif
from PIL import Image

from backend.app.image_service import convert_upload, inspect_image, is_heif


def make_heic(orientation=6):
    image = Image.new('RGB', (400, 300), (200, 80, 40))
    exif = Image.Exif()
    exif[274] = orientation
    exif.get_ifd(34665)[36867] = '2026:07:01 10:20:30'
    exif.get_ifd(34853).update({1: 'N', 2: (33.0, 30.0, 0.0), 3: 'E', 4: (126.0, 30.0, 0.0)})
    out = io.BytesIO()
    image.save(out, format='HEIF', exif=exif.tobytes(), quality=80)
    return out.getvalue()


def test_heic_becomes_jpeg_with_date_gps_and_rotation():
    data = make_heic()
    assert is_heif(data)
    jpeg, name, mime = convert_upload(data, 'IMG_0001.HEIC', '')
    assert name == 'IMG_0001.jpg' and mime == 'image/jpeg' and not is_heif(jpeg)
    meta = inspect_image(jpeg, mime)
    assert meta['mime'] == 'image/jpeg'
    assert (meta['width'], meta['height']) == (300, 400)
    assert meta['captured_at'].startswith('2026-07-01T10:20:30')
    assert round(meta['latitude'], 2) == 33.5 and round(meta['longitude'], 2) == 126.5


def test_heic_conversion_is_repeatable_for_idempotent_retries():
    data = make_heic()
    assert convert_upload(data, 'a.heic', 'image/heic')[0] == convert_upload(data, 'a.heic', 'image/heic')[0]


def test_jpeg_passes_through_untouched():
    out = io.BytesIO(); Image.new('RGB', (10, 10)).save(out, format='JPEG')
    assert convert_upload(out.getvalue(), 'x.jpg', 'image/jpeg') == (out.getvalue(), 'x.jpg', 'image/jpeg')


def test_broken_heic_is_a_clear_error():
    import pytest
    from backend.app.image_service import ImageError
    with pytest.raises(ImageError) as err:
        convert_upload(make_heic()[:200], 'b.heic', 'image/heic')
    assert err.value.code == 'INVALID_IMAGE'


assert pillow_heif


def test_nonstandard_jpg_type_is_accepted():
    out = io.BytesIO(); Image.new('RGB', (10, 10)).save(out, format='JPEG')
    assert inspect_image(out.getvalue(), 'image/jpg')['mime'] == 'image/jpeg'


def test_phone_multi_picture_jpeg_is_a_jpeg():
    from backend.app.image_service import prepare_image
    out = io.BytesIO()
    first, extra = Image.new('RGB', (60, 40), 'red'), Image.new('RGB', (30, 20), 'gray')
    first.save(out, format='MPO', save_all=True, append_images=[extra])
    assert Image.open(io.BytesIO(out.getvalue())).format == 'MPO'
    meta = inspect_image(out.getvalue(), 'image/jpeg')
    assert meta['mime'] == 'image/jpeg' and (meta['width'], meta['height']) == (60, 40)
    assert Image.open(io.BytesIO(prepare_image(out.getvalue()))).size == (60, 40)
