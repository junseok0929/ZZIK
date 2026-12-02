"""Fill missing photo quality values (for AI Best Pick) from the originals already in storage.

Photos uploaded before quality was computed at upload have none, so the "추천 후보" view skips them.
Runs on the EC2 inside the api container (Pillow only, no outside calls). Shows how many photos it
will read and asks before starting.

  docker compose cp scripts/backfill_quality.py api:/tmp/backfill_quality.py
  docker compose exec api python /tmp/backfill_quality.py --album <앨범 ID>
  docker compose exec api python /tmp/backfill_quality.py --all
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Works from the repository (scripts/) and from inside the container (/app).
for candidate in (Path(__file__).resolve().parents[1], Path('/app')):
    if (candidate / 'backend' / 'app').is_dir():
        sys.path.insert(0, str(candidate))
        break

from sqlalchemy import select  # noqa: E402

from backend.app import quality  # noqa: E402
from backend.app.db import SessionLocal  # noqa: E402
from backend.app.models import Album, Photo  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='품질 값이 없는 사진을 원본에서 계산해 채워요.')
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--album', help='이 앨범만 (앨범 ID)')
    target.add_argument('--all', action='store_true', help='모든 앨범')
    parser.add_argument('--yes', action='store_true', help='확인 없이 바로 실행')
    args = parser.parse_args(argv)

    with SessionLocal() as db:
        query = select(Photo.id, Photo.album_id, Photo.quality).order_by(Photo.album_id, Photo.id)
        if args.album:
            if not db.get(Album, args.album):
                print(f'앨범을 찾을 수 없어요: {args.album}')
                return 1
            query = query.where(Photo.album_id == args.album)
        rows = [row for row in db.execute(query).all() if not row.quality]
        names = dict(db.execute(select(Album.id, Album.name)).all())
        if not rows:
            print('품질 값이 비어 있는 사진이 없어요.')
            return 0
        counts: dict[str, int] = {}
        for row in rows:
            counts[row.album_id] = counts.get(row.album_id, 0) + 1
        for album_id, count in counts.items():
            print(f'- {names.get(album_id, album_id)} ({album_id}): {count}장')
        print(f'총 {len(rows)}장의 원본을 읽어 품질 값을 계산해요.')
        if not args.yes and input('진행할까요? [y/N] ').strip().lower() not in {'y', 'yes'}:
            print('취소했어요.')
            return 0
        done = [0]

        def progress(photo_id, ok):
            done[0] += 1
            print(f'[{done[0]}/{len(rows)}] {photo_id} {"완료" if ok else "실패"}')

        filled, failed = quality.fill(db, [row.id for row in rows], progress)
    print(f'채움 {filled}장 · 실패 {failed}장')
    return 0 if not failed else 2


if __name__ == '__main__':
    raise SystemExit(main())
