"""On-server face matching with OpenCV's YuNet (find a face) and SFace (128-d face features).

Claude still decides where people are; this module only turns each face Claude found into a
feature vector and compares it with faces members have already named in the same album.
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
    import numpy as np
    _, _, recognizer = _load()
    vector = recognizer.feature(recognizer.alignCrop(image, row)).flatten().astype(float)
    norm = float(np.linalg.norm(vector))
    return [round(float(x) / norm, 5) for x in vector] if norm else []


def _detect(image):
    _, detector, _ = _load()
    height, width = image.shape[:2]
    detector.setInputSize((width, height))
    _, rows = detector.detect(image)
    return [] if rows is None else list(rows)


def embed_boxes(data: bytes, boxes: list[dict]) -> list[list[float] | None]:
    """One feature vector per 0-1 box (Claude's approximate head box), or None if no face is there."""
    if not boxes or not available():
        return [None] * len(boxes)
    try:
        with _lock:
            image = _decode(data)
            height, width = image.shape[:2]
            result = []
            for box in boxes:
                # Claude's boxes are approximate: look in a generously padded region around them.
                pad_w, pad_h = box['width'] * .6, box['height'] * .6
                x0 = max(0, int((box['left'] - pad_w) * width))
                y0 = max(0, int((box['top'] - pad_h) * height))
                x1 = min(width, int((box['left'] + box['width'] + pad_w) * width))
                y1 = min(height, int((box['top'] + box['height'] + pad_h) * height))
                crop = image[y0:y1, x0:x1]
                if crop.shape[0] < 24 or crop.shape[1] < 24:
                    result.append(None)
                    continue
                rows = _detect(crop)
                if not rows:
                    result.append(None)
                    continue
                center = ((box['left'] + box['width'] / 2) * width - x0, (box['top'] + box['height'] / 2) * height - y0)
                row = min(rows, key=lambda r: (r[0] + r[2] / 2 - center[0]) ** 2 + (r[1] + r[3] / 2 - center[1]) ** 2)
                result.append(_feature(crop, row))
            return result
    except Exception:
        log.exception('Face embedding failed')
        return [None] * len(boxes)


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


def best_match(vector, people: dict[str, list[list[float]]]):
    """(person_id, score) of the closest named person, comparing against each of their samples."""
    best = (None, 0.0)
    for person_id, samples in people.items():
        score = max((similarity(vector, s) for s in samples), default=0.0)
        if score > best[1]:
            best = (person_id, score)
    return best
