"""일일 업무 늦은 예약 대비 — 중복 실행 막기(guard) + 안 돌았을 때 알림(watch).

GitHub 예약(cron)은 몇 시간씩 늦거나 아예 빠질 때가 있다 (2026-11-24 진단: 08:30 예약이 정오까지 시작 안 함).
그래서 사람이 수동으로 먼저 돌릴 수 있게 하되, 그 뒤 늦게 도착한 예약 실행은 장부를 두 번 처리하지 않게 건너뛴다.

  python3 scripts/daily_guard.py guard   일일 업무 첫 작업. 예약 실행인데 오늘(KST) 이미 성공한 일일 업무가 있고
                                         자산 줄이 기대 거래일까지 있으면 skip=true (2026-11-29: 자산 줄 조건 추가)
                                         (수동 실행은 절대 건너뛰지 않음 — 일부러 다시 돌리는 경우가 있음)
                                         API 오류 등 확인 못 하면 skip=false (실행을 잃는 것보다 안전)
  python3 scripts/daily_guard.py watch   지연 감시. 가장 최근에 지난 예약일(KST, 화~토 08:47) 이후 일일 업무가
                                         대기·실행·완료 어느 것도 없으면 텔레그램 알림
                                         (2026-12-02: 감시 예약이 17시간 늦게 돌아 다음날 04:15 에 '오늘' 을 보고 오탐 → 수정)

필요 환경 변수: GH_TOKEN, GITHUB_REPOSITORY (워크플로가 자동으로 줌), watch 는 TELEGRAM_BOT_TOKEN·TELEGRAM_CHAT_ID
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
WORKFLOW = "score.yml"
EQUITY = Path("ledger/shadow_equity.csv")   # 자산 줄 (수리 ①, 2026-11-29)
SCHEDULE_KST = "08:47"   # score.yml cron "47 23 * * 1-5" (UTC)
RUN_WEEKDAYS_KST = {1, 2, 3, 4, 5}   # 위 예약의 한국 요일 = 화~토 (datetime.weekday: 월=0)
# 수동 실행 금지 시간 (CLAUDE.md) — 알림에 같이 적는다
NO_MANUAL = {"2026-11-27": "08:30~15:00"}


def kst_date(ts: str) -> str:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(KST).strftime("%Y-%m-%d")


def should_skip(runs: list[dict], today: str, own_id: int | None, event: str, autorun: str = "true",
                eq_last: str | None = None, expected: str | None = None) -> tuple[bool, str]:
    """예약·외부 호출 실행이고, 오늘(KST) 만들어진 다른 일일 업무가 성공했거나 도는 중이면 건너뛴다.
    외부 호출(event="external") 은 GitHub 예약이 안 뜰 때 본사 예약 작업이 깨우는 것 — 변수 AUTORUN 이 true 가 아니면 항상 건너뛰고,
    이미 도는 실행이 있어도 건너뛴다 (장부 이중 처리 방지). 실패만 있는 날은 실행 (재시도).

    수리 ① (2026-11-29): 오늘 성공 실행이 있어도 자산 줄(`ledger/shadow_equity.csv`) 마지막 날짜(eq_last)가
    기대 거래일(expected, 휴장일 달력 기준)보다 이르면 다시 돈다 (시세가 늦게 와 하루 전 값으로 '성공'한 경우).
    둘 중 하나라도 모르면 예전처럼 성공 실행만 본다."""
    external = event == "external"
    if external and autorun != "true":
        return True, "외부 호출인데 AUTORUN 이 true 가 아니라 건너뜀"
    if event != "schedule" and not external:
        return False, f"{event} 실행 — 건너뛰지 않음"
    for r in runs:
        if r.get("id") == own_id:
            continue
        if kst_date(r.get("created_at", "1970-01-01T00:00:00Z")) != today:
            continue
        done = r.get("status") == "completed"
        if done and r.get("conclusion") == "success":
            if eq_last and expected and eq_last < expected:
                return False, (f"오늘({today} KST) 성공한 일일 업무(run {r.get('id')})는 있지만 자산 줄이 {eq_last} 까지뿐 "
                               f"(기대 거래일 {expected}) — 시세가 늦게 왔을 수 있어 다시 실행")
            return True, f"오늘({today} KST) 이미 성공한 일일 업무 있음: run {r.get('id')} ({r.get('event')}) — 중복이라 건너뜀"
        if external and not done:
            return True, f"오늘({today} KST) 이미 도는 일일 업무 있음: run {r.get('id')} ({r.get('event')}) — 중복이라 건너뜀"
    return False, f"오늘({today} KST) 성공한 일일 업무 없음 — 실행"


def equity_status(path: Path = EQUITY, now_et: datetime | None = None) -> tuple[str | None, str | None]:
    """(자산 줄 마지막 날짜, 기대 거래일). 못 읽으면 None — 그때는 예전 규칙으로 판단."""
    try:
        rows = [ln.split(",", 1)[0].strip() for ln in path.read_text(encoding="utf-8").splitlines()[1:] if ln.strip()]
        last = max(rows) if rows else None
    except OSError:
        last = None
    try:
        sys.path.insert(0, str(Path(__file__).parent))
        import market_calendar as MC
        exp = MC.expected_session(now_et).strftime("%Y-%m-%d")
    except Exception as ex:   # 달력을 못 읽으면 예전 규칙 (건너뛸 수 있음)
        print(f"기대 거래일 계산 실패({type(ex).__name__}) — 예전 규칙(오늘 성공 실행)만 봄")
        exp = None
    return last, exp


def missing_today(runs: list[dict], today: str) -> bool:
    """오늘(KST) 일일 업무가 대기·실행 중·완료(결과 무관) 어느 것도 없으면 True."""
    return not any(kst_date(r.get("created_at", "1970-01-01T00:00:00Z")) == today for r in runs)


def fetch_runs() -> list[dict]:
    repo = os.environ["GITHUB_REPOSITORY"]
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{WORKFLOW}/runs?per_page=20"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read()).get("workflow_runs", [])


def set_output(k: str, v: str) -> None:
    p = os.environ.get("GITHUB_OUTPUT")
    if p:
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{k}={v}\n")


def guard() -> int:
    today = datetime.now(KST).strftime("%Y-%m-%d")
    own = int(os.environ.get("GITHUB_RUN_ID") or 0) or None
    try:
        eq_last, expected = equity_status()
        print(f"자산 줄 마지막 {eq_last} · 기대 거래일 {expected}")
        skip, why = should_skip(fetch_runs(), today, own, os.environ.get("EVENT", ""), os.environ.get("AUTORUN", ""),
                                eq_last, expected)
    except Exception as ex:   # 확인 못 하면 실행 (실행을 잃는 것보다 안전). 단 외부 호출은 확인 못 하면 건너뜀 (이중 처리 방지)
        skip = os.environ.get("EVENT", "") == "external"
        why = "실행 기록 확인 실패 — 외부 호출이라 건너뜀" if skip else f"실행 기록 확인 실패({type(ex).__name__}) — 그냥 실행"
    print(why)
    set_output("skip", "true" if skip else "false")
    return 0


def watch_day(now: datetime) -> str:
    """지금 시각까지 가장 최근에 지난 일일 업무 예약일(KST, 화~토 08:47).

    감시 예약 자체가 몇 시간~하루 늦게 돌 수 있다 (12-01 11:13 예약분이 12-02 04:15 KST 에 실행).
    그때 '오늘' 을 보면 아직 예약 전인 날을 '안 돌았다' 고 잘못 알린다 → 이미 지난 예약일을 본다."""
    now = now.astimezone(KST)
    hh, mm = (int(x) for x in SCHEDULE_KST.split(":"))
    for back in range(8):
        slot = (now - timedelta(days=back)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if slot.weekday() in RUN_WEEKDAYS_KST and slot <= now:
            return slot.strftime("%Y-%m-%d")
    raise AssertionError("예약 요일 설정 오류")   # 8일 안에 반드시 있음


def missing_since(runs: list[dict], day: str) -> bool:
    """day(KST) 이후 만들어진 일일 업무가 대기·실행 중·완료(결과 무관) 어느 것도 없으면 True.
    예약이 자정을 넘겨 다음날 만들어진 실행도 그 예약일 몫으로 센다."""
    return not any(kst_date(r.get("created_at", "1970-01-01T00:00:00Z")) >= day for r in runs)


def watch() -> int:
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    day = watch_day(now)
    runs = fetch_runs()
    if not missing_since(runs, day):
        print(f"예약일 {day} (KST) 이후 일일 업무 기록 있음 — 알림 없음 (지금 {now:%m-%d %H:%M} KST)")
        return 0
    repo = os.environ["GITHUB_REPOSITORY"]
    link = f"https://github.com/{repo}/actions/workflows/{WORKFLOW}"
    msg = (f"⏰ <b>일일 업무가 아직 시작 안 됨</b> ({now:%m-%d %H:%M} KST, 예약 {day[5:]} {SCHEDULE_KST})\n"
           f"GitHub 예약 지연일 수 있어요. 수동 실행해도 늦은 예약분은 자동으로 건너뜁니다.\n")
    if today in NO_MANUAL:
        msg += f"⚠️ 오늘은 {NO_MANUAL[today]} KST 수동 실행 금지 — 그 뒤에 판단하세요.\n"
    msg += link
    print(msg)
    sys.path.insert(0, str(Path(__file__).parent))
    import notify
    notify.send(msg)
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "guard":
        sys.exit(guard())
    if cmd == "watch":
        sys.exit(watch())
    print(__doc__)
    sys.exit(2)
