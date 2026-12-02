"""미국 주식시장(NYSE) 거래일 달력 — 휴장일·반일장을 빼고 거래일을 센다 (2026-11-29, 수리 PR ③).

왜: 예전에는 pd.bdate_range / BDay 로 '평일 = 거래일'로 셌다. 그래서 11-26(추수감사절 휴장)도 거래일로 들어가
    재진입 금지 5거래일이 실제로는 4거래일에 풀렸다. docs/분석/11-27봉누락_원인·영향_2026-11-28.md 7-1절.

목록: firm/market_calendar.yaml (이 파일만 고치면 모든 사용처가 같이 바뀜).
PyYAML 없이 표준 라이브러리만 쓴다 — 라이브러리 설치 전 단계(일일 업무 guard)에서도 읽기 위해서.
날짜 인자는 date · datetime · pandas.Timestamp · 'YYYY-MM-DD' 문자열 모두 받는다.

  count(a, b)          a 에서 b 까지 몇 거래일 지났나 = len(pd.bdate_range(a, b)) - 1 의 거래일판
  add(d, n)            d 다음 n번째 거래일
  prev_session(d)      d 바로 전 거래일
  expected_session(t)  미국 동부 시각 t 에 이미 확정돼 있어야 할 마지막 거래일 (마감 + 30분 지나면 그날)
"""
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

CAL = Path("firm/market_calendar.yaml")
ET = ZoneInfo("America/New_York")
SETTLE_MIN = 30          # 마감 30분 뒤를 확정으로 본다 (gate.SETTLE_ET 16:30 과 같은 여유)
_cache: dict = {}


def _d(x) -> date:
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    return date.fromisoformat(str(x)[:10])


def load(path: Path | None = None) -> dict:
    """달력 읽기. 파일이 없으면 빈 달력(평일 = 거래일, 예전 방식)과 경고."""
    path = Path(path or CAL)
    key = str(path.resolve()) if path.exists() else str(path)
    if key in _cache:
        return _cache[key]
    cal = {"holidays": set(), "half_days": set(), "first": None, "last": None, "path": str(path), "warned": False}
    if not path.exists():
        print(f"::warning::거래일 달력 {path} 없음 — 평일을 모두 거래일로 셈 (예전 방식)", file=sys.stderr)
        cal["warned"] = True
    else:
        sec = None
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.split("#", 1)[0].rstrip()
            if not s.strip():
                continue
            m = re.match(r"^(\w+):\s*(\S*)\s*$", s)
            if m:
                sec, val = m.group(1), m.group(2)
                if sec in ("first", "last") and val:
                    cal[sec] = date.fromisoformat(val)
                continue
            m = re.match(r"^\s+-\s*(\d{4}-\d{2}-\d{2})\s*$", s)
            if m and sec in ("holidays", "half_days"):
                cal[sec].add(date.fromisoformat(m.group(1)))
    _cache[key] = cal
    return cal


def _check_range(d: date, cal: dict) -> None:
    if cal["warned"] or cal["first"] is None:
        return
    if d < cal["first"] or d > cal["last"]:
        print(f"::warning::{d} 은 거래일 달력 범위({cal['first']}~{cal['last']}) 밖 — 평일을 거래일로 셈. "
              f"{cal['path']} 에 휴장일 추가 필요", file=sys.stderr)
        cal["warned"] = True


def is_session(x, cal: dict | None = None) -> bool:
    cal = cal or load()
    d = _d(x)
    _check_range(d, cal)
    return d.weekday() < 5 and d not in cal["holidays"]


def is_half_day(x, cal: dict | None = None) -> bool:
    cal = cal or load()
    return _d(x) in cal["half_days"]


def sessions(a, b, cal: dict | None = None) -> list[date]:
    """a~b (양끝 포함) 사이 거래일 목록."""
    cal = cal or load()
    a, b = _d(a), _d(b)
    out, d = [], a
    while d <= b:
        if is_session(d, cal):
            out.append(d)
        d += timedelta(days=1)
    return out


def count(a, b, cal: dict | None = None) -> int:
    """len(pd.bdate_range(a, b)) - 1 의 거래일판. a 가 거래일이면 'a 뒤로 b 까지 몇 거래일'."""
    return len(sessions(a, b, cal)) - 1


def add(x, n: int, cal: dict | None = None) -> date:
    """x 다음 n번째 거래일 (n ≥ 1). x + BDay(n) 의 거래일판."""
    cal = cal or load()
    d, k = _d(x), 0
    while k < n:
        d += timedelta(days=1)
        if is_session(d, cal):
            k += 1
    return d


def prev_session(x, cal: dict | None = None) -> date:
    """x 바로 전 거래일. x - BDay(1) 의 거래일판."""
    cal = cal or load()
    d = _d(x) - timedelta(days=1)
    while not is_session(d, cal):
        d -= timedelta(days=1)
    return d


def settle_time(x, cal: dict | None = None) -> tuple[int, int]:
    """그날 봉이 확정됐다고 보는 미국 동부 시각 (반일장 13:30, 평일 16:30)."""
    h = 13 if is_half_day(x, cal) else 16
    return h, SETTLE_MIN


def expected_session(now_et: datetime | None = None, cal: dict | None = None) -> date:
    """지금(미국 동부) 이미 확정돼 있어야 할 마지막 거래일."""
    cal = cal or load()
    now_et = (now_et or datetime.now(ET)).astimezone(ET)
    today = now_et.date()
    if is_session(today, cal) and (now_et.hour, now_et.minute) >= settle_time(today, cal):
        return today
    return prev_session(today, cal)
