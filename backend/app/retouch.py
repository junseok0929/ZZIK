"""Skin and face retouching for versions: warmth, skin brightness, skin smoothing, slimmer face.

Skin work is limited to skin-coloured pixels around detected faces (or skin-coloured pixels anywhere
when no face is found), with soft mask edges so it blends in. The face slim is a gentle inward warp of
the cheeks and jaw of each detected face. Without the face models, face slim is skipped.
"""
from __future__ import annotations

import numpy as np
from PIL import Image

from . import faces as face_ai


def _skin_mask(rgb: np.ndarray, boxes) -> np.ndarray:
    import cv2
    ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
    _, cr, cb = cv2.split(ycrcb)
    mask = ((cr >= 133) & (cr <= 180) & (cb >= 77) & (cb <= 135)).astype(np.float32)
    h, w = mask.shape
    if boxes:
        area = np.zeros_like(mask)
        for x, y, bw, bh in boxes:  # face plus neck and a bit around it
            x0, x1 = int(max(0, x - bw * .6)), int(min(w, x + bw * 1.6))
            y0, y1 = int(max(0, y - bh * .5)), int(min(h, y + bh * 2.0))
            area[y0:y1, x0:x1] = 1
        mask *= area
    k = max(3, int(min(h, w) * .012) | 1)
    mask = cv2.GaussianBlur(mask, (k, k), 0)
    return mask[..., None]


def _slim(rgb: np.ndarray, boxes, strength: float) -> np.ndarray:
    import cv2
    h, w = rgb.shape[:2]
    map_x, map_y = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    out_x = map_x.copy()
    for x, y, bw, bh in boxes:
        cx, cy = x + bw / 2, y + bh * .62
        rx, ry = bw * .8, bh * .62
        x0, x1 = int(max(0, cx - rx)), int(min(w, cx + rx + 1))
        y0, y1 = int(max(0, cy - ry)), int(min(h, cy + ry + 1))
        if x1 <= x0 or y1 <= y0:
            continue
        gx, gy = map_x[y0:y1, x0:x1], map_y[y0:y1, x0:x1]
        d = ((gx - cx) / rx) ** 2 + ((gy - cy) / ry) ** 2
        falloff = np.clip(1 - d, 0, 1) ** 2
        # Mostly cheeks and jaw: fades in below the eyes.
        lower = np.clip((gy - (y + bh * .35)) / (bh * .35), 0, 1)
        # Sample from farther out so the face edges move toward its centre line.
        out_x[y0:y1, x0:x1] = gx + (gx - cx) * (.14 * strength) * falloff * lower
    return cv2.remap(rgb, out_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


def retouch(image: Image.Image, adjust: dict) -> Image.Image:
    import cv2
    rgb = np.asarray(image.convert('RGB'), dtype=np.uint8).copy()
    warmth = adjust.get('warmth', 0)
    tone, smooth, slim = adjust.get('skin_tone', 0), adjust.get('skin_smooth', 0), adjust.get('face_slim', 0)
    boxes = face_ai.detect_boxes(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)) if (tone or smooth or slim) else []
    if slim and boxes:
        rgb = _slim(rgb, boxes, slim)
    work = rgb.astype(np.float32)
    if warmth:
        work[..., 0] *= 1 + .12 * warmth
        work[..., 2] *= 1 - .12 * warmth
    if tone or smooth:
        mask = _skin_mask(rgb, boxes)
        if smooth:
            side = min(rgb.shape[:2])
            d = max(5, int(side * .008)) | 1
            soft = cv2.bilateralFilter(rgb, d, 30 + 40 * smooth, d * 2).astype(np.float32)
            work = work + (soft - work) * mask * (.85 * smooth)
        if tone:
            # Brighter skin also loses a little redness; darker skin gains a little warmth.
            target = work * (1 + .2 * tone)
            target[..., 0] -= 6 * tone
            work = work + (target - work) * mask
    return Image.fromarray(np.clip(work, 0, 255).astype(np.uint8), 'RGB')
