"""주간 회의 늦은 예약 대비 — 같은 주 중복 실행 막기 (2026-11-28 사용자 지시).

GitHub 예약(cron)은 몇 시간씩 늦거나 빠진다. 그래서 사람이 수동으로 먼저 돌린 뒤 늦게 도착한 예약 실행이
같은 주에 회의를 한 번 더 하지 않게 한다 (AI 호출·일지·설정 변경이 두 번 되는 것을 막음).
scripts/daily_guard.py 와 같은 원칙: **예약 실행만** 건너뛴다. 수동 실행은 절대 건너뛰지 않는다.

판단 근거는 회의 일지의 제목 줄 `## YYYY-MM-DD <회의 이름>` 이다 (회의가 돌 때마다 맨 위에 한 줄 씀).
같은 ISO 주(월~일)에 이미 제목이 있으면 skip=true. 일지가 없거나 읽지 못하면 skip=false (실행을 잃는 것보다 안전).
외부 호출·권한 없음 (저장소 파일만 읽음).

사용: python3 scripts/weekly_guard.py <일지 경로> "<회의 이름>"   (환경 변수 EVENT = github.event_name)
"""
from __future__ import annotations

import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path


def should_skip(journal: str, title: str, today: date, event: str) -> tuple[bool, str]:
    if event != "schedule":
        return False, f"{event} 실행 — 건너뛰지 않음"
    week = today.isocalendar()[:2]
    for m in re.finditer(rf"^## (\d{{4}}-\d{{2}}-\d{{2}}) {re.escape(title)}\s*$", journal, re.M):
        try:
            d = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if d.isocalendar()[:2] == week:
            return True, f"이번 주({today} 기준 ISO {week[0]}-W{week[1]:02d}) 이미 {d} {title} 기록 있음 — 중복이라 건너뜀"
    return False, f"이번 주 {title} 기록 없음 — 실행"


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
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"skip={'true' if skip else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
