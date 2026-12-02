"""On-server face matching with OpenCV's YuNet (find a face) and SFace (128-d face features).

Claude decides where most people are; this module turns each face into a feature vector from the
original photo (only the area around the face is examined) and also scans the whole photo for faces
Claude missed. Vectors are compared with faces members already named in the same album.
Vectors never leave the server, and an album owner can turn the feature off, which deletes them.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

log = logging.getLogger(__name__)

MODEL_DIR = Path(os.environ.get('FACE_MODEL_DIR', '/app/models'))
DETECTOR = 'face_detection_yunet_2023mar.onnx'
RECOGNIZER = 'face_recognition_sface_2021dec.onnx'
# SFace cosine similarity: OpenCV suggests 0.363 for "same person".
AUTO_MATCH = float(os.environ.get('FACE_AUTO_MATCH', '0.42'))  # assign without asking
SUGGEST_MATCH = float(os.environ.get('FACE_SUGGEST_MATCH', '0.30'))  # ask "is this 민지?"
MAX_SAMPLES = 30
# Auto-naming also needs a clear winner and agreement among a person's best samples.
MARGIN = float(os.environ.get('FACE_MATCH_MARGIN', '0.05'))  # 1st vs 2nd person score gap
TOP_K = 3  # average of a person's best 3 samples must pass too (one odd sample can't decide)
# Faces OpenCV finds that Claude did not: confident and big enough only.
EXTRA_MIN_SCORE = float(os.environ.get('FACE_EXTRA_MIN_SCORE', '0.85'))
EXTRA_MIN_PX = int(os.environ.get('FACE_EXTRA_MIN_PX', '40'))  # face width in original pixels
EXTRA_MAX = 10
# Too small or blurry faces are not kept as samples of what a person looks like.
SAMPLE_MIN_PX = int(os.environ.get('FACE_SAMPLE_MIN_PX', '48'))
SAMPLE_MIN_SHARPNESS = float(os.environ.get('FACE_SAMPLE_MIN_SHARPNESS', '20'))
SCAN_MAX_SIDE = 2560  # whole-photo scan size (the display copy is 1600)
REDUCE_ABOVE = 16_000_000  # decode very large originals at half size to save memory

_lock = threading.Lock()  # OpenCV DNN objects are not thread-safe
_models = None


def available() -> bool:
    return (MODEL_DIR / DETECTOR).is_file() and (MODEL_DIR / RECOGNIZER).is_file()


def _load():
    global _models
    if _models is None:
        import cv2
        detector = cv2.FaceDetectorYN.create(str(MODEL_DIR / DETECTOR), '', (320, 320), 0.6)
        recognizer = cv2.FaceRecognizerSF.create(str(MODEL_DIR / RECOGNIZER), '')
        _models = (cv2, detector, recognizer)
    return _models


def _decode(data: bytes):
    cv2, _, _ = _load()
    import numpy as np
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError('image decode failed')
    return image


def _feature(image, row) -> list[float]:
    return _face_info(image, row)['emb']


def _face_info(image, row, scale: float = 1.0) -> dict:
    """Feature vector plus how usable the face is: width in original pixels and sharpness."""
    import numpy as np
    cv2, _, recognizer = _load()
    aligned = recognizer.alignCrop(image, row)
    vector = recognizer.feature(aligned).flatten().astype(float)
    norm = float(np.linalg.norm(vector))
    sharpness = float(cv2.Laplacian(cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())
    return {'emb': [round(float(x) / norm, 5) for x in vector] if norm else [],
            'px': int(round(float(row[2]) * scale)), 'sharpness': round(sharpness, 1)}


def _decode_original(data: bytes):
    """(image, scale): very large originals are decoded at half size; scale maps back to original px."""
    cv2, _, _ = _load()
    import io
    import numpy as np
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as probe:
            width, height = probe.size
    except Exception:
        width = height = 0
    reduce = width * height > REDUCE_ABOVE
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_REDUCED_COLOR_2 if reduce else cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError('image decode failed')
    return image, (2.0 if reduce else 1.0)


def _detect(image):
    _, detector, _ = _load()
    height, width = image.shape[:2]
    detector.setInputSize((width, height))
    _, rows = detector.detect(image)
    return [] if rows is None else list(rows)


def _in_box(image, box: dict, scale: float):
    """Face info for one 0-1 box (Claude's approximate head box), or None if no face is there."""
    height, width = image.shape[:2]
    # Claude's boxes are approximate: look in a generously padded region around them.
    pad_w, pad_h = box['width'] * .6, box['height'] * .6
    x0 = max(0, int((box['left'] - pad_w) * width))
    y0 = max(0, int((box['top'] - pad_h) * height))
    x1 = min(width, int((box['left'] + box['width'] + pad_w) * width))
    y1 = min(height, int((box['top'] + box['height'] + pad_h) * height))
    crop = image[y0:y1, x0:x1]
    if crop.shape[0] < 24 or crop.shape[1] < 24:
        return None
    rows = _detect(crop)
    if not rows:
        return None
    center = ((box['left'] + box['width'] / 2) * width - x0, (box['top'] + box['height'] / 2) * height - y0)
    row = min(rows, key=lambda r: (r[0] + r[2] / 2 - center[0]) ** 2 + (r[1] + r[3] / 2 - center[1]) ** 2)
    return _face_info(crop, row, scale)


def _scan(image, scale: float) -> list[dict]:
    """Confident, big-enough faces anywhere in the photo, as 0-1 boxes with their face info."""
    cv2, _, _ = _load()
    height, width = image.shape[:2]
    shrink = min(1.0, SCAN_MAX_SIDE / max(height, width))
    small = cv2.resize(image, (int(width * shrink), int(height * shrink)), interpolation=cv2.INTER_AREA) if shrink < 1 else image
    found = []
    for row in _detect(small):
        score = float(row[-1])
        full = row.copy()
        full[:14] = row[:14] / shrink  # back to the decoded image's pixels
        if score < EXTRA_MIN_SCORE or full[2] * scale < EXTRA_MIN_PX:
            continue
        x, y, w, h = (float(v) for v in full[:4])
        box = {'left': max(0.0, x / width), 'top': max(0.0, y / height),
               'width': min(w / width, 1 - max(0.0, x / width)), 'height': min(h / height, 1 - max(0.0, y / height))}
        if box['width'] <= 0 or box['height'] <= 0:
            continue
        found.append({'box': {k: round(v, 4) for k, v in box.items()}, 'score': round(score, 3),
                      'info': _face_info(image, full, scale)})
    found.sort(key=lambda f: -f['info']['px'])
    return found[:EXTRA_MAX]


def analyze_photo(data: bytes, boxes: list[dict], find_extra: bool = True) -> dict:
    """{'faces': [info|None per box], 'extra': [{box, score, info}]} from the original photo.

    Only the area around each box is examined for the box faces; the whole-photo scan for faces
    Claude missed runs on a copy capped at SCAN_MAX_SIDE.
    """
    empty = {'faces': [None] * len(boxes), 'extra': []}
    if not available() or (not boxes and not find_extra):
        return empty
    try:
        with _lock:
            image, scale = _decode_original(data)
            return {'faces': [_in_box(image, box, scale) for box in boxes],
                    'extra': _scan(image, scale) if find_extra else []}
    except Exception:
        log.exception('Face analysis failed')
        return empty


def embed_boxes(data: bytes, boxes: list[dict]) -> list[list[float] | None]:
    """One feature vector per 0-1 box, or None if no face is there."""
    return [info['emb'] if info else None for info in analyze_photo(data, boxes, find_extra=False)['faces']]


def embed_largest(data: bytes) -> list[float] | None:
    """Feature vector of the biggest face in a reference photo."""
    if not available():
        return None
    try:
        with _lock:
            image = _decode(data)
            rows = _detect(image)
            return _feature(image, max(rows, key=lambda r: r[2] * r[3])) if rows else None
    except Exception:
        log.exception('Reference face embedding failed')
        return None


def detect_boxes(image, max_side: int = 1024) -> list[tuple[float, float, float, float]]:
    """(x, y, w, h) of faces in a BGR image, in that image's pixels. Detects on a smaller copy."""
    if not available():
        return []
    try:
        cv2, _, _ = _load()
        height, width = image.shape[:2]
        scale = min(1.0, max_side / max(height, width))
        small = cv2.resize(image, (max(1, int(width * scale)), max(1, int(height * scale))), interpolation=cv2.INTER_AREA) if scale < 1 else image
        with _lock:
            rows = _detect(small)
        return [tuple(float(v) / scale for v in row[:4]) for row in rows]
    except Exception:
        log.exception('Face detection failed')
        return []


def similarity(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b)) if a and b and len(a) == len(b) else 0.0


def rank(vector, people: dict[str, list[list[float]]]) -> list[tuple[float, float, str]]:
    """[(best, top3 average, person_id)] for every person with samples, best first."""
    ranked = []
    for person_id, samples in people.items():
        scores = sorted((similarity(vector, s) for s in samples), reverse=True)
        if scores:
            top = scores[:TOP_K]
            ranked.append((scores[0], sum(top) / len(top), person_id))
    ranked.sort(reverse=True)
    return ranked


def score_for(vector, samples: list[list[float]]) -> float | None:
    scores = [similarity(vector, s) for s in samples]
    return round(max(scores), 3) if scores else None


def good_sample(quality: dict | None) -> bool:
    """Unknown quality (older faces, reference photos) is allowed; tiny or blurry faces are not."""
    if not quality:
        return True
    return quality.get('px', SAMPLE_MIN_PX) >= SAMPLE_MIN_PX and quality.get('sharpness', SAMPLE_MIN_SHARPNESS) >= SAMPLE_MIN_SHARPNESS


def prune_samples(samples: list[dict], limit: int = MAX_SAMPLES) -> list[dict]:
    """Over the limit, drop one of the two most alike samples until it fits, so varied angles and
    lighting stay. The newest sample (first) and the reference photo (photo_id None) are kept."""
    samples = list(samples)
    while len(samples) > limit:
        keep = {i for i, s in enumerate(samples) if i == 0 or s.get('photo_id') is None}
        pair, closest = None, -2.0
        for i in range(len(samples)):
            for j in range(i + 1, len(samples)):
                score = similarity(samples[i].get('emb') or [], samples[j].get('emb') or [])
                if score > closest and not (i in keep and j in keep):
                    pair, closest = (i, j), score
        if pair is None:
            samples.pop()
            continue
        i, j = pair
        samples.pop(j if j not in keep else i)
    return samples


def best_match(vector, people: dict[str, list[list[float]]]):
    """(person_id, score) of the closest named person, comparing against each of their samples."""
    best = (None, 0.0)
    for person_id, samples in people.items():
        score = max((similarity(vector, s) for s in samples), default=0.0)
        if score > best[1]:
            best = (person_id, score)
    return best
