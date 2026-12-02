"""Check face matching thresholds against what members actually did with automatic matches.

Reads face_feedback (scores only) and prints, for each candidate threshold, how often an automatic
name would have been right (precision) and how many real matches it would have caught (recall),
for both the auto-naming threshold (FACE_AUTO_MATCH) and the suggestion threshold (FACE_SUGGEST_MATCH).
Change the thresholds with those environment variables; this script never changes anything.

  docker compose cp scripts/evaluate_face_thresholds.py api:/tmp/evaluate_face_thresholds.py
  docker compose exec api python /tmp/evaluate_face_thresholds.py            # all albums
  docker compose exec api python /tmp/evaluate_face_thresholds.py --album <앨범 ID>
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

for candidate in (Path(__file__).resolve().parents[1], Path('/app')):
    if (candidate / 'backend' / 'app').is_dir():
        sys.path.insert(0, str(candidate))
        break

from sqlalchemy import select  # noqa: E402

from backend.app import faces as face_ai  # noqa: E402
from backend.app.db import SessionLocal  # noqa: E402
from backend.app.models import FaceFeedback  # noqa: E402

CANDIDATES = [round(0.20 + 0.05 * i, 2) for i in range(9)]  # 0.20 … 0.60


def evaluate(rows, threshold: float, auto: bool, margin: float = face_ai.MARGIN) -> dict:
    """Precision/recall if the server had used this threshold.

    A proposal counts as right when the member accepted it. Real matches are the faces whose person
    the member confirmed and the server could score: accepted proposals, corrections to another
    known person, and faces named by hand that the server never proposed (kind 'manual').
    """
    fired = right = real = caught = 0
    for row in rows:
        proposed = row.kind in ('auto', 'suggestion') and row.score is not None
        correct = row.outcome == 'accepted'
        fires = proposed and row.score >= threshold
        if auto and fires:  # auto-naming also needs the top-3 average and a clear lead
            fires = (row.top3 is None or row.top3 >= threshold) and (row.margin is None or row.margin >= margin)
        fired += fires
        right += fires and correct
        known = correct or row.true_score is not None
        if known:
            real += 1
            caught += (fires and correct) or (row.kind == 'manual' and row.true_score >= threshold)
    return {'threshold': threshold, 'fired': fired, 'right': right, 'real': real,
            'precision': right / fired if fired else None, 'recall': caught / real if real else None}


def table(rows, current: float, auto: bool) -> str:
    title = f"자동 지정 기준값 (현재 FACE_AUTO_MATCH={current})" if auto else f"제안 기준값 (현재 FACE_SUGGEST_MATCH={current})"
    lines = [title, f"{'기준값':>7} | {'제안/지정 수':>9} | {'맞은 비율(정밀도)':>14} | {'찾은 비율(재현율)':>14} | {'놓친 비율':>8}"]
    pct = lambda v: '   -  ' if v is None else f'{v * 100:5.1f}%'
    for threshold in sorted(set(CANDIDATES + [round(current, 2)])):
        r = evaluate(rows, threshold, auto)
        mark = ' ← 현재' if abs(threshold - current) < 1e-9 else ''
        missed = None if r['recall'] is None else 1 - r['recall']
        lines.append(f"{threshold:>7.2f} | {r['fired']:>9} | {pct(r['precision']):>14} | {pct(r['recall']):>14} | {pct(missed):>8}{mark}")
    return '\n'.join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='얼굴 자동 인식 기준값별 정밀도·재현율을 보여 줘요.')
    parser.add_argument('--album', help='이 앨범의 기록만 (앨범 ID)')
    args = parser.parse_args(argv)
    with SessionLocal() as db:
        query = select(FaceFeedback)
        if args.album:
            query = query.where(FaceFeedback.album_id == args.album)
        rows = db.scalars(query).all()
    if not rows:
        print('아직 얼굴 인식 기록이 없어요. "OO님일까요?"나 자동 지정에 답한 기록이 쌓이면 다시 실행해 주세요.')
        return 0
    counts: dict[str, int] = {}
    for row in rows:
        counts[f'{row.kind}/{row.outcome}'] = counts.get(f'{row.kind}/{row.outcome}', 0) + 1
    print(f'기록 {len(rows)}건: ' + ', '.join(f'{k} {v}' for k, v in sorted(counts.items())))
    print(f'(자동 지정은 1·2등 점수 차 {face_ai.MARGIN} 이상, 상위 3개 평균도 기준 이상일 때만)\n')
    print(table(rows, face_ai.AUTO_MATCH, auto=True))
    print()
    print(table(rows, face_ai.SUGGEST_MATCH, auto=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
