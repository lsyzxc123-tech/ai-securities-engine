"""주간 회의 늦은 예약 대비 — 같은 주 중복 실행 막기 (2026-11-28 사용자 지시).

GitHub 예약(cron)은 몇 시간씩 늦거나 빠진다. 그래서 사람이 수동으로 먼저 돌린 뒤 늦게 도착한 예약 실행이
같은 주에 회의를 한 번 더 하지 않게 한다 (AI 호출·일지·설정 변경이 두 번 되는 것을 막음).
scripts/daily_guard.py 와 같은 원칙: **예약 실행만** 건너뛴다. 수동 실행은 절대 건너뛰지 않는다.

판단 근거는 회의 일지의 제목 줄 `## YYYY-MM-DD <회의 이름>` 이다 (회의가 돌 때마다 맨 위에 한 줄 씀).
오늘 포함 최근 4일(UTC 날짜) 안에 제목이 있으면 skip=true. 일지가 없거나 읽지 못하면 skip=false (실행을 잃는 것보다 안전).
  - 처음(#99)에는 '같은 ISO 주'로 봤다. 주 경계(일요일 → 월요일 UTC)를 넘겨 늦게 온 예약이 한 번 더 돌거나,
    월요일에 늦게 돈 회의 때문에 그 주 일요일 정기 회의가 건너뛰어질 수 있어 날짜 간격으로 바꿨다 (2026-11-28).
  - 주간 회의는 7일 간격이라 지난주 회의(7일 전)는 4일 창 밖 → 정기 회의는 항상 돈다.
판단 결과는 로그와 실행 요약(GITHUB_STEP_SUMMARY)에 남긴다. 외부 호출·권한 없음 (저장소 파일만 읽음).

사용: python3 scripts/weekly_guard.py <일지 경로> "<회의 이름>"   (환경 변수 EVENT = github.event_name)
"""
from __future__ import annotations

import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path


WINDOW_DAYS = 4   # 오늘 포함 최근 4일 (오늘, 1~3일 전)


def should_skip(journal: str, title: str, today: date, event: str, window: int = WINDOW_DAYS) -> tuple[bool, str]:
    if event != "schedule":
        return False, f"{event} 실행 — 건너뛰지 않음"
    for m in re.finditer(rf"^## (\d{{4}}-\d{{2}}-\d{{2}}) {re.escape(title)}\s*$", journal, re.M):
        try:
            d = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if 0 <= (today - d).days < window:
            return True, f"최근 {window}일 안({today} 기준)에 이미 {d} {title} 기록 있음 — 중복이라 건너뜀"
    return False, f"최근 {window}일 안에 {title} 기록 없음 — 실행"


def main(argv: list[str]) -> int:
    path, title = Path(argv[1]), argv[2]
    event = os.environ.get("EVENT", "")
    today = datetime.now(timezone.utc).date()   # 회의 스크립트도 실행기(UTC) 날짜로 제목을 씀
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    skip, why = should_skip(text, title, today, event)
    print(why)
    summ = os.environ.get("GITHUB_STEP_SUMMARY")
    if summ:
        with open(summ, "a", encoding="utf-8") as f:
            f.write(f"{'⏭️ 건너뜀' if skip else '▶️ 실행'} — {why}\n")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"skip={'true' if skip else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
