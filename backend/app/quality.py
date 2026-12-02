"""Photo quality values (sharpness, exposure, perceptual hash) for the AI Best Pick grouping.

Computed on the EC2 with Pillow only. The worker used to be the only place that filled them, and it
skips analysis in Lambda mode, so uploads and re-analysis fill them here instead.
"""
from __future__ import annotations

import logging

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .image_service import quality_metrics
from . import storage as storage_module
from .models import Photo

log = logging.getLogger(__name__)


def safe_metrics(data: bytes, label: str = '') -> dict:
    """Quality values for an original, or {} if they can't be computed (never blocks an upload)."""
    try:
        return quality_metrics(data)
    except Exception:
        log.exception('Quality metrics failed for %s', label or 'photo')
        return {}


def missing(db: Session, photo_ids) -> list[str]:
    rows = db.execute(select(Photo.id, Photo.quality).where(Photo.id.in_(list(photo_ids)))).all()
    return [row.id for row in rows if not row.quality]


def fill(db: Session, photo_ids, progress=None) -> tuple[int, int]:
    """Read each original and store its quality values. Returns (filled, failed)."""
    storage = storage_module.get_storage()  # looked up per call (tests and scripts swap it)
    filled = failed = 0
    for photo_id in photo_ids:
        row = db.execute(select(Photo.id, Photo.original_key, Photo.quality).where(Photo.id == photo_id)).first()
        if not row or row.quality:
            continue
        try:
            values = safe_metrics(storage.get(row.original_key), photo_id)
        except Exception:
            log.exception('Original missing for %s', photo_id)
            values = {}
        if values:
            # Only this column: the analysis result may be saving the same row meanwhile.
            db.execute(update(Photo).where(Photo.id == photo_id).values(quality=values))
            db.commit()
            filled += 1
        else:
            failed += 1
        if progress:
            progress(photo_id, bool(values))
    return filled, failed


def fill_later(bind, photo_ids):
    """Background task after a re-analysis request: the response does not wait for the originals."""
    with Session(bind, expire_on_commit=False) as db:
        fill(db, photo_ids)
