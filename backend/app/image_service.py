"""A single original-based, orientation-normalized sRGB rendering pipeline."""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pillow_heif
from PIL import Image, ImageCms, ImageEnhance, ImageOps
from .config import settings

pillow_heif.register_heif_opener()

RENDERER_VERSION = "pillow-v1"
MAX_UPLOAD_BYTES = settings.max_upload_bytes
MAX_IMAGE_PIXELS = settings.max_image_pixels
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
SRGB_BYTES = SRGB.tobytes()


class ImageError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _open(data: bytes) -> Image.Image:
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise ImageError("IMAGE_SIZE_LIMIT", f"사진은 {MAX_UPLOAD_BYTES // 1024 // 1024}MB 이하로 올려 주세요.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data))
            if image.format not in {"JPEG", "MPO", "PNG"}:
                raise ImageError("UNSUPPORTED_IMAGE", "JPEG, PNG, HEIC 사진을 지원해요.")
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ImageError("IMAGE_PIXEL_LIMIT", "사진의 픽셀 수가 너무 많아요.")
            image.verify()
            image = Image.open(io.BytesIO(data))
            image.load()
            return image
    except ImageError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImageError("IMAGE_PIXEL_LIMIT", "사진의 픽셀 수가 너무 많아요.") from exc
    except Exception as exc:
        raise ImageError("INVALID_IMAGE", "사진 파일을 읽을 수 없어요. 정상적인 JPEG 또는 PNG 파일을 올려 주세요.") from exc


HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"}


def is_heif(data: bytes) -> bool:
    return len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in HEIF_BRANDS


def heif_to_jpeg(data: bytes) -> bytes:
    """iPhone HEIC -> JPEG once at upload, so storage, rendering and Lambda only ever see JPEG/PNG.
    pillow-heif applies the rotation itself and resets EXIF orientation; date/GPS EXIF is kept."""
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise ImageError("IMAGE_SIZE_LIMIT", f"사진은 {MAX_UPLOAD_BYTES // 1024 // 1024}MB 이하로 올려 주세요.")
    try:
        image = Image.open(io.BytesIO(data))
        if image.format != "HEIF":
            raise ImageError("UNSUPPORTED_IMAGE", "JPEG, PNG, HEIC 사진을 지원해요.")
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise ImageError("IMAGE_PIXEL_LIMIT", "사진의 픽셀 수가 너무 많아요.")
        image.load()
        exif, icc = image.info.get("exif"), image.info.get("icc_profile")
        rgb = image.convert("RGB")
    except ImageError:
        raise
    except Exception as exc:
        raise ImageError("INVALID_IMAGE", "HEIC 사진을 읽을 수 없어요. 다른 사진을 올려 주세요.") from exc
    extra = {k: v for k, v in (("exif", exif), ("icc_profile", icc)) if v}
    for quality in (95, 90, 85, 80):
        output = io.BytesIO()
        rgb.save(output, format="JPEG", quality=quality, subsampling=0, optimize=True, **extra)
        if output.tell() <= MAX_UPLOAD_BYTES:
            return output.getvalue()
    raise ImageError("IMAGE_SIZE_LIMIT", "변환한 사진이 너무 커요. 더 작은 사진을 올려 주세요.")


def convert_upload(data: bytes, filename: str | None, content_type: str | None):
    """Returns (data, filename, content_type), with HEIC turned into JPEG."""
    if not is_heif(data):
        return data, filename, content_type
    stem = Path(filename or "photo").stem or "photo"
    return heif_to_jpeg(data), f"{stem}.jpg", "image/jpeg"


def _metadata(image: Image.Image) -> dict:
    result = {"captured_at": None, "capture_timezone": None, "latitude": None, "longitude": None}
    try:
        exif = image.getexif()
        exif_ifd = exif.get_ifd(34665) if 34665 in exif else {}
        captured = exif_ifd.get(36867) or exif.get(36867) or exif.get(306)
        offset = exif_ifd.get(36881) or exif.get(36881)
        if captured:
            dt = datetime.strptime(str(captured).strip("\x00"), "%Y:%m:%d %H:%M:%S")
            if offset and re.fullmatch(r"[+-]\d{2}:\d{2}", str(offset)):
                hours, minutes = map(int, str(offset)[1:].split(":"))
                if hours <= 23 and minutes <= 59:
                    sign = 1 if str(offset)[0] == "+" else -1
                    dt = dt.replace(tzinfo=timezone(sign * timedelta(hours=hours, minutes=minutes)))
                    result["capture_timezone"] = str(offset)
            result["captured_at"] = dt.isoformat()
    except (ValueError, TypeError, KeyError, OSError, SyntaxError):
        pass
    try:
        gps = image.getexif().get_ifd(34853)
        def coordinate(values, ref, positive):
            degrees, minutes, seconds = (float(x) for x in values)
            value = degrees + minutes / 60 + seconds / 3600
            return value if str(ref).upper() == positive else -value
        if gps.get(2) and gps.get(4):
            lat = coordinate(gps[2], gps.get(1), "N")
            lon = coordinate(gps[4], gps.get(3), "E")
            if math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
                result.update(latitude=lat, longitude=lon)
    except (ValueError, TypeError, KeyError, ZeroDivisionError, OSError, SyntaxError):
        pass
    return result


def inspect_image(data: bytes, content_type: str | None = None) -> dict:
    image = _open(data)
    # MPO = a JPEG with extra pictures (phone HDR/depth data); its first picture is a normal JPEG.
    mime = "image/jpeg" if image.format in {"JPEG", "MPO"} else "image/png"
    declared = (content_type or "").partition(";")[0].lower().strip()
    declared = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "image/x-png": "image/png"}.get(declared, declared)
    if declared and declared not in {mime, "application/octet-stream"}:
        raise ImageError("IMAGE_MIME_MISMATCH", "파일 형식과 실제 사진 형식이 달라요.")
    oriented = ImageOps.exif_transpose(image)
    return {"width": oriented.width, "height": oriented.height, "mime": mime,
            "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data),
            "original_width": image.width, "original_height": image.height,
            "orientation": image.getexif().get(274, 1), **_metadata(image)}


def normalized_image(data: bytes) -> Image.Image:
    image = ImageOps.exif_transpose(_open(data))
    icc = image.info.get("icc_profile")
    if icc:
        try:
            source = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            # Preserve alpha independently when converting RGB-compatible profiles.
            alpha = image.getchannel("A") if "A" in image.getbands() else None
            image = ImageCms.profileToProfile(image.convert("RGB") if alpha else image,
                                              source, SRGB, outputMode="RGB")
            if alpha is not None:
                background = Image.new("RGB", image.size, "white")
                background.paste(image, mask=alpha)
                image = background
        except (OSError, ValueError, ImageCms.PyCMSError) as exc:
            raise ImageError("INVALID_COLOR_PROFILE", "사진의 색상 프로필을 읽을 수 없어요. sRGB로 변환해 주세요.") from exc
    elif "A" in image.getbands() or image.mode == "P":
        rgba = image.convert("RGBA")
        background = Image.new("RGB", image.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    else:
        image = image.convert("RGB")
    return image


def _settings(brightness: float, saturation: float) -> tuple[float, float]:
    try:
        b, s = float(brightness), float(saturation)
    except (TypeError, ValueError) as exc:
        raise ImageError("INVALID_EDIT_SETTINGS", "보정 설정값을 확인해 주세요.") from exc
    if not math.isfinite(b) or not math.isfinite(s) or not .25 <= b <= 2 or not 0 <= s <= 2:
        raise ImageError("INVALID_EDIT_SETTINGS", "밝기는 0.25–2, 채도는 0–2 사이여야 해요.")
    return b, s


def _jpeg(image: Image.Image, quality: int = 92) -> bytes:
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=quality, subsampling=0,
               optimize=True, icc_profile=SRGB_BYTES)
    return output.getvalue()


# Skin and face adjustments: name -> (min, max). 0 means "off", so old versions render exactly as before.
ADJUST_RANGES = {"warmth": (-1.0, 1.0), "skin_tone": (-1.0, 1.0), "skin_smooth": (0.0, 1.0), "face_slim": (0.0, 1.0)}


def _adjust(adjust: dict | None) -> dict:
    result = {}
    for name, value in (adjust or {}).items():
        if name not in ADJUST_RANGES:
            continue
        try:
            value = float(value or 0)
        except (TypeError, ValueError) as exc:
            raise ImageError("INVALID_EDIT_SETTINGS", "보정 설정값을 확인해 주세요.") from exc
        low, high = ADJUST_RANGES[name]
        if not math.isfinite(value) or not low <= value <= high:
            raise ImageError("INVALID_EDIT_SETTINGS", "보정 설정값이 허용 범위를 벗어났어요.")
        if abs(value) >= .005:
            result[name] = round(value, 3)
    return result


def render_image(data: bytes, brightness: float = 1, saturation: float = 1,
                 max_size: int | None = None, adjust: dict | None = None) -> bytes:
    b, s = _settings(brightness, saturation)
    extra = _adjust(adjust)
    image = normalized_image(data)
    # Always brightness then saturation on the original; resize only afterwards.
    image = ImageEnhance.Brightness(image).enhance(b)
    image = ImageEnhance.Color(image).enhance(s)
    if max_size:
        image.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    if extra:
        # Skin/face work runs after resizing so previews stay fast; strengths scale with image size.
        from .retouch import retouch
        image = retouch(image, extra)
    return _jpeg(image)


def prepare_image(data: bytes, max_size: int = 1600) -> bytes:
    result = render_image(data, max_size=max_size)
    if len(result) > 5 * 1024 * 1024:
        result = render_image(data, max_size=1200)
    return result


def crop_face(data: bytes, box: dict, padding: float = 0.35, min_side: int = 160) -> bytes:
    """Square-ish JPEG around a 0-1 face box, padded and upscaled so it works as a reference photo."""
    image = normalized_image(data)
    w, h = image.size
    left, top = box['left'] * w, box['top'] * h
    bw, bh = box['width'] * w, box['height'] * h
    side = max(bw, bh) * (1 + 2 * padding)
    cx, cy = left + bw / 2, top + bh / 2
    x0, y0 = max(0, round(cx - side / 2)), max(0, round(cy - side / 2))
    x1, y1 = min(w, round(cx + side / 2)), min(h, round(cy + side / 2))
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise ImageError("FACE_BOX_INVALID", "얼굴 위치가 올바르지 않아요.")
    face = image.crop((x0, y0, x1, y1))
    if min(face.size) < min_side:
        scale = min_side / min(face.size)
        face = face.resize((round(face.width * scale), round(face.height * scale)), Image.Resampling.LANCZOS)
    return _jpeg(face)


def thumbnail_image(data: bytes) -> bytes:
    return render_image(data, max_size=480)


def render_cache_key(original_hash: str, brightness: float, saturation: float,
                     max_size: int | None = None, adjust: dict | None = None) -> str:
    b, s = _settings(brightness, saturation)
    settings_ = {"original": original_hash, "brightness": b, "saturation": s,
                 "renderer": RENDERER_VERSION, "format": "jpeg", "size": max_size}
    extra = _adjust(adjust)
    if extra:  # versions without skin/face edits keep their existing cache keys
        settings_["adjust"] = extra
        settings_["retouch"] = "retouch-v1"
    payload = json.dumps(settings_, sort_keys=True)
    return "renders/" + hashlib.sha256(payload.encode()).hexdigest() + ".jpg"


def quality_metrics(data: bytes) -> dict:
    image = normalized_image(data).convert("L")
    # Same exact 384x384 preprocessing for every candidate; these are comparative signals.
    gray = ImageOps.fit(image, (384, 384), method=Image.Resampling.LANCZOS)
    pixels = list(gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata())
    width = 384
    laplacian = [pixels[i - width] + pixels[i + width] + pixels[i - 1] + pixels[i + 1] - 4 * pixels[i]
                 for y in range(1, 383) for x in range(1, 383) for i in [y * width + x]]
    mean = sum(laplacian) / len(laplacian)
    variance = sum((value - mean) ** 2 for value in laplacian) / len(laplacian)
    tiny_image = image.resize((9, 8), Image.Resampling.LANCZOS)
    tiny = list(tiny_image.get_flattened_data() if hasattr(tiny_image, "get_flattened_data") else tiny_image.getdata())
    dhash = 0
    for y in range(8):
        for x in range(8):
            dhash = (dhash << 1) | int(tiny[y * 9 + x] > tiny[y * 9 + x + 1])
    clipped = sum(value <= 8 or value >= 247 for value in pixels) / len(pixels)
    return {"perceptual_hash": f"{dhash:016x}", "sharpness": round(variance, 3),
            "exposure": round(sum(pixels) / len(pixels) / 255, 5),
            "clipped_fraction": round(clipped, 5), "preprocessing": "gray-center-fit-384-v1"}


def similar_groups(photos: list[dict]) -> list[dict]:
    """Complete-link grouping avoids a weak chain merging different moments."""
    def close(a, b):
        aq, bq = a.get("quality") or {}, b.get("quality") or {}
        ah, bh = aq.get("perceptual_hash"), bq.get("perceptual_hash")
        if not ah or not bh:
            return False
        distance = (int(ah, 16) ^ int(bh, 16)).bit_count()
        ad, bd = a.get("captured_at"), b.get("captured_at")
        if not ad or not bd:
            return a.get("sha256") is not None and a.get("sha256") == b.get("sha256")
        try:
            delta = abs((datetime.fromisoformat(str(ad)) - datetime.fromisoformat(str(bd))).total_seconds())
        except (ValueError, TypeError):
            return False
        return delta <= 120 and distance <= 6 and same_people(a, b) and shared_scene(a, b)

    def people_of(photo):
        return {person.get("id") for person in photo.get("people") or [] if person.get("id")}

    def same_people(a, b):
        # Same named people in both shots. A photo with nobody named yet doesn't block grouping.
        ap, bp = people_of(a), people_of(b)
        return not ap or not bp or ap == bp

    def shared_scene(a, b):
        # At least one scene tag in common. A photo without tags doesn't block grouping.
        at, bt = set(a.get("tags") or []), set(b.get("tags") or [])
        return not at or not bt or bool(at & bt)
    groups: list[list[dict]] = []
    for photo in photos:
        group = next((g for g in groups if all(close(photo, member) for member in g)), None)
        if group is None:
            groups.append([photo])
        else:
            group.append(photo)
    results = []
    for group in groups:
        if len(group) < 2:
            continue
        def ranking(photo):
            quality = photo.get("quality") or {}
            faces = photo.get("faces") or []
            closed = sum(face.get("eyes_open") is False for face in faces)
            return (closed, quality.get("clipped_fraction", 1), -quality.get("sharpness", 0))
        ordered = sorted(group, key=ranking)
        recommended = ordered[:min(3, max(1, len(ordered) // 2))]
        reasons = {}
        for photo in recommended:
            q = photo.get("quality") or {}
            reasons[photo["id"]] = []
            if q.get("sharpness", 0) >= max((p.get("quality") or {}).get("sharpness", 0) for p in group):
                reasons[photo["id"]].append("비슷한 사진 중 덜 흔들림")
            if q.get("clipped_fraction", 1) <= min((p.get("quality") or {}).get("clipped_fraction", 1) for p in group):
                reasons[photo["id"]].append("밝거나 어둡게 뭉개진 부분이 적음")
            if any(f.get("eyes_open") is False for p in group for f in p.get("faces", [])) and not any(f.get("eyes_open") is False for f in photo.get("faces", [])):
                reasons[photo["id"]].append("눈 감은 사람이 적음")
        results.append({"id": hashlib.sha256("|".join(sorted(p["id"] for p in group)).encode()).hexdigest()[:16],
                        "photos": group, "recommended_ids": [p["id"] for p in recommended], "reasons": reasons})
    return results
