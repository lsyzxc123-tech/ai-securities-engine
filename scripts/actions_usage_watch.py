"""월 비용 감시 — ① GitHub Actions 사용 시간(비공개 저장소 합계)이 1,500분을 넘으면, ② AI API 비용이 월 상한의 80% 를 넘으면
텔레그램 알림 (① 2026-11-30 사용자 승인 "승인", ② 같은 날 "ㅇㅇㅇ").

왜: 무료 한도는 월 2,000분(비공개 저장소 6개 공유, 매월 1일 초기화). 11월 말 한도 근처까지 썼는데 알림이 없었다.
    기존 감시(scripts/autoloop/budget.py, 80% 경고)는 `매일 점검관` 준비 단계에서만 도는데, 점검관을 11-23 에 꺼서
    그 뒤로 사용 시간 갱신·경고가 멈췄다 (ops/autoloop.json budget.updated_utc = 2026-11-23).

방법 (새 예약·AI 호출 없음): 이미 화~토 11:13 KST 에 도는 `일일 업무 지연 감시`(daily-watchdog.yml) 안의 한 단계.
  - 이번 달(UTC) 만든 실행을 저장소별로 읽고, 실행마다 작업(job)별 경과 시간을 분 단위로 올림해 더한다
    (GitHub 청구 방식과 같은 '작업별 올림'). 작업 목록을 못 읽은 실행은 실행 전체 경과 시간으로 대신 센다.
  - 공개 저장소(대시보드)는 무료라 빼고, self-hosted 러너 작업도 뺀다.
  - 합계 ≥ WARN_MIN 이면 감시가 돌 때마다(화~토 하루 1번) 알림. 한도(QUOTA_MIN) 이상이면 문구를 바꿔 알림.
  - 읽지 못한 저장소가 있으면 숫자와 상관없이 알림 (조용히 통과시키지 않음).
  - 추정치다. 실제 청구 화면 숫자와 다를 수 있다.
② API 비용: 기존 계산(scripts/autoloop/budget.api_costs — 본사 장부·점검관/연구원 비용 장부·chart-ai·earnings-ai 비용 기록)을
   그대로 불러 상한(ops/autoloop.json monthly_api_cap_usd, 기본 $40)과 비교. 80% 이상이면 알림, 100% 이상이면 문구를 바꿔 알림.
   기존 budget.py 의 '100% 면 점검관·연구원 자동 정지'는 옮기지 않는다 (둘 다 꺼져 있고, 여기서는 알림만).
   비용 기록을 못 읽은 부서가 있으면 함께 적는다.
알림만 한다. 실행·머지·장부·설정은 건드리지 않는다.
"""
import json
import math
import os
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

WARN_MIN = 1500     # 알림 기준 (사용자 승인 2026-11-30)
QUOTA_MIN = 2000    # GitHub 무료 한도 (월)
REPOS = ["ai-securities", "earnings-ai", "chart-ai", "swing-lab", "momentum-bot", "ai-securities-dashboard"]
API_WARN_RATIO = 0.8   # 기존 budget.py 와 같은 80%
MAX_PAGES = 20      # 저장소당 실행 목록 최대 2,000건
WORKERS = 8


def _ts(t: str) -> datetime:
    return datetime.fromisoformat(t.replace("Z", "+00:00"))


def ceil_min(start: str | None, end: str | None) -> int:
    """작업 하나의 청구 분 (올림). 시간이 없거나 0초 이하면 0."""
    if not start or not end:
        return 0
    s = (_ts(end) - _ts(start)).total_seconds()
    return math.ceil(s / 60) if s > 0 else 0


def run_minutes(run: dict, jobs: list[dict] | None) -> int:
    """실행 하나의 청구 분 추정. jobs=None 이면 실행 전체 경과 시간 × 시도 횟수로 대신 센다."""
    if run.get("status") != "completed" or run.get("conclusion") == "skipped":
        return 0
    if jobs is None:
        m = ceil_min(run.get("run_started_at"), run.get("updated_at"))
        return max(1, m) * int(run.get("run_attempt") or 1)
    tot = 0
    for j in jobs:
        if "self-hosted" in (j.get("labels") or []):
            continue
        tot += ceil_min(j.get("started_at"), j.get("completed_at"))
    return tot


def _get(url: str, token: str):
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": f"Bearer {token}", "User-Agent": "ai-securities-usage-watch"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


def repo_minutes(owner: str, repo: str, token: str, month_start: str, get=_get) -> int | None:
    """비공개 저장소의 이번 달 청구 분 추정. 공개면 None (무료)."""
    from home_repo import api_repo   # 본사 실행은 워크플로가 도는 저장소에 있다 (공개 엔진 분리)
    base = f"https://api.github.com/repos/{owner}/{api_repo(repo)}"
    if not get(base, token).get("private", True):
        return None
    runs = []
    for page in range(1, MAX_PAGES + 1):
        b = get(f"{base}/actions/runs?per_page=100&page={page}&created=%3E%3D{month_start}", token).get("workflow_runs", [])
        runs += [r for r in b if r.get("status") == "completed" and r.get("conclusion") != "skipped"]
        if len(b) < 100:
            break

    def one(r: dict) -> int:
        try:
            jobs = get(f"{base}/actions/runs/{r['id']}/jobs?filter=all&per_page=100", token).get("jobs")
        except Exception:
            jobs = None
        return run_minutes(r, jobs)

    with ThreadPoolExecutor(WORKERS) as ex:   # 실행 수백 건 → 감시 단계 시간 제한(분) 안에 끝나게 동시에 읽음
        return sum(ex.map(one, runs))


def message(per: dict, unknown: list[str], month: str) -> str | None:
    """알림 문구. 보낼 필요 없으면 None."""
    total = sum(per.values())
    if total < WARN_MIN and not unknown:
        return None
    rows = "\n".join(f"· {k}: {v}분" for k, v in sorted(per.items(), key=lambda x: -x[1]))
    if total >= QUOTA_MIN:
        head = f"🛑 <b>{month} GitHub Actions 약 {total}분 — 무료 {QUOTA_MIN}분을 넘었어요</b> (추정)"
        tail = "비공개 저장소 실행이 유료가 되거나 멈출 수 있어요. 일회성 백테스트·수동 실행을 멈추세요."
    elif total >= WARN_MIN:
        head = f"⚠️ <b>{month} GitHub Actions 약 {total}분 — 알림 기준 {WARN_MIN}분을 넘었어요</b> (무료 {QUOTA_MIN}분, 추정)"
        tail = "남은 기간엔 일회성 백테스트·수동 실행을 줄이세요."
    else:
        head = f"❔ <b>{month} GitHub Actions 사용 시간 일부를 못 읽었어요</b> (읽은 것만 약 {total}분)"
        tail = ""
    if unknown:
        tail = (tail + "\n" if tail else "") + "못 읽은 저장소: " + ", ".join(unknown) + " — 합계가 실제보다 작을 수 있어요."
    return f"{head}\n{rows}\n{tail}".strip()


def api_message(api: dict, cap: float, month: str) -> str | None:
    """API 비용 알림 문구. 보낼 필요 없으면 None."""
    total = float(api.get("total", 0))
    used = total / cap if cap else 0
    if used < API_WARN_RATIO:
        return None
    rows = "\n".join(f"· {k}: ${v:.2f}" for k, v in sorted(api.get("items", {}).items(), key=lambda x: -x[1]))
    if used >= 1:
        head = f"🛑 <b>{month} AI API 비용 ${total:.2f} — 월 상한 ${cap:.0f} 에 도달했어요</b>"
    else:
        head = f"⚠️ <b>{month} AI API 비용 ${total:.2f} — 월 상한 ${cap:.0f} 의 {used * 100:.0f}% 예요</b>"
    notes = api.get("notes") or []
    tail = ("못 읽음: " + ", ".join(notes) + " — 실제 비용이 더 클 수 있어요.") if notes else ""
    return f"{head}\n{rows}\n{tail}".strip()


def api_check(month: str) -> tuple[str, str | None]:
    """(로그 한 줄, 알림 문구 또는 None). 계산 실패도 알림 (조용히 통과시키지 않음)."""
    try:
        sys.path.insert(0, str(Path(__file__).parent))
        from autoloop import budget
        st = json.loads(Path("ops/autoloop.json").read_text(encoding="utf-8"))
        cap = float(st.get("monthly_api_cap_usd", 40.0))
        api = budget.api_costs(month)
    except Exception as ex:
        return f"API 비용 계산 실패 {type(ex).__name__}", f"❔ <b>{month} AI API 비용을 계산하지 못했어요</b> ({type(ex).__name__}) — 비용 감시가 멈춘 상태예요."
    log = f"{month} API ${api['total']:.2f} / 상한 ${cap:.0f}" + (f" · 못 읽음 {api['notes']}" if api.get("notes") else "")
    return log, api_message(api, cap, month)


def main() -> int:
    now = datetime.now(timezone.utc)
    month = now.strftime("%Y-%m")
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    per, unknown = {}, []
    for repo in REPOS:
        tok = os.environ.get("GH_TOKEN" if repo == "ai-securities" else "DEPT_READ_TOKEN", "")
        if not tok:
            unknown.append(repo)
            continue
        try:
            m = repo_minutes(owner, repo, tok, f"{month}-01")
        except Exception as ex:
            print(f"{repo} 사용 시간 못 읽음: {type(ex).__name__}")
            unknown.append(repo)
            continue
        if m is not None:
            per[repo] = m
    print(f"{month} Actions 비공개 합계 약 {sum(per.values())}분 / 알림 {WARN_MIN} / 한도 {QUOTA_MIN} · "
          + ", ".join(f"{k} {v}" for k, v in per.items()) + (f" · 못 읽음 {unknown}" if unknown else ""))
    alog, amsg = api_check(month)
    print(alog)
    umsg = message(per, unknown, month)
    if umsg and unknown and sum(per.values()) < WARN_MIN and now.weekday() != 0:
        print("못 읽은 저장소 알림은 월요일에만 보냄:", unknown)   # 하루 여러 번 반복 방지
        umsg = None
    msgs = [m for m in (umsg, amsg) if m]
    if not msgs:
        print("알림 없음")
        return 0
    msg = "\n\n".join(msgs)
    print(msg)
    try:
        sys.path.insert(0, str(Path(__file__).parent))
        import notify
        notify.send(msg)
    except Exception as ex:   # 알림 실패는 로그로만 (감시 작업을 실패로 만들지 않음)
        print(f"::warning::텔레그램 알림 실패 ({type(ex).__name__}: {ex})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
