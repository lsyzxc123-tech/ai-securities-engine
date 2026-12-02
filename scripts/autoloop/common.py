"""자동 개발 루프 공용 함수 — 상태 파일, 보호 파일 규칙, GitHub API, 텔레그램, git 저장.

설계: docs/자동개발루프.md
"""
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

STATE = Path("ops/autoloop.json")
KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")

# 자동 머지 금지 (사람이 GitHub에서 직접 검토). 루프가 자기 안전장치를 고치지 못하도록 루프 자신도 포함.
PROTECTED = [
    r"^firm/limits\.yaml$", r"^firm/gate_rules\.yaml$",          # 한도·거부권·리스크 규칙
    r"^scripts/score\.py$", r"^scripts/gate\.py$",              # 채점·게이트 계산
    r"^firm/decisions/", r"^docs/게이트_",                       # 평가 기준 문서
    r"^firm/tunable\.yaml$", r"^firm/history\.json$", r"^agents/registry\.json$",  # 회의가 관리하는 값
    r"^desk/", r"^ledger/",                                       # 장부·기록
    r"^\.github/", r"^CLAUDE\.md$", r"^\.claude/", r"^scripts/autoloop/", r"^scripts/check_steps\.py$",
    r"^tests/", r"^ops/",                                         # 루프 자신·검사, ops/autoloop.json 의 경보 기준값(rules) 포함
    r"^research/(prereg|experiments)/", r"^research/log\.", r"^research/run\.py$",  # 사전 등록·실험·기록 (진행기만 씀)
    r"^docs/research_backlog\.md$",
]
# 실전 자금 매매 관련 — 이 경로로는 PR 자체를 만들지 않는다.
LIVE_PATH = [r"(^|/)(broker|alpaca|live|orders?)[^/]*\.py$"]
LIVE_TEXT = re.compile(r"alpaca|APCA_|broker|place_order|submit_order|live_trad|mode:\s*(paper|live)", re.I)
# 점검관이 main에 바로 올릴 수 있는 경로 (문서·분석)
DIRECT_OK = [r"^reports/점검/"]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def match(path: str, pats: list[str]) -> bool:
    return any(re.search(p, path) for p in pats)


# ---------- 상태 ----------
def load_state() -> dict:
    st = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    st.setdefault("enabled", True)
    st.setdefault("mode", "dryrun")
    st.setdefault("start_date", "2026-11-13")
    st.setdefault("cost_cap_usd", 1.0)
    st.setdefault("last_update_id", 0)
    st.setdefault("reports", {})
    st.setdefault("merged", [])
    st.setdefault("log", [])
    st.setdefault("budget", {})        # 이번 달 비용·Actions 사용 시간 (budget.py)
    st.setdefault("warned", {})        # 이번 달 보낸 경고 (같은 경고 반복 방지)
    st.setdefault("research", {"cost_cap_usd": 2.0, "monthly_max": 4})
    return st


def save_state(st: dict) -> None:
    st["log"] = st.get("log", [])[-200:]
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def log(st: dict, msg: str) -> None:
    print(msg)
    st.setdefault("log", []).append(f"{now_utc():%Y-%m-%dT%H:%MZ} {msg}")


def active(st: dict) -> tuple[bool, str]:
    """루프가 지금 돌아도 되는지 (정지 여부, 시작일)."""
    if not st.get("enabled", True):
        return False, "정지 상태 (ops/autoloop.json enabled=false)"
    today = now_utc().astimezone(KST).strftime("%Y-%m-%d")
    if today < st.get("start_date", "2026-11-13"):
        return False, f"시작일 {st['start_date']} 전 (오늘 {today} 한국)"
    return True, ""


def paused(st: dict, who: str) -> str:
    """점검관·연구원이 멈춰야 하는 이유 (없으면 빈 문자열). 일일 운영과는 무관."""
    if st.get("budget_paused"):
        return "월 비용 상한 도달: " + st["budget_paused"]
    if who == "inspector" and st.get("inspector_paused"):
        return "점검관 정지: " + st["inspector_paused"]
    if who == "researcher" and st.get("researcher_paused"):
        return "연구원 정지: " + st["researcher_paused"]
    return ""


# ---------- GitHub ----------
def repo() -> str:
    return os.environ["GITHUB_REPOSITORY"]


def gh(method: str, path: str, body: dict | None = None, token: str | None = None):
    url = path if path.startswith("http") else f"https://api.github.com/repos/{repo()}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": f"Bearer {token or os.environ['GH_TOKEN']}", "User-Agent": "ai-securities-autoloop"})
    with urllib.request.urlopen(req, timeout=30) as r:
        txt = r.read().decode()
        return json.loads(txt) if txt else {}


def pr_files(n: int) -> list[dict]:
    out, page = [], 1
    while True:
        b = gh("GET", f"/pulls/{n}/files?per_page=100&page={page}")
        out += b
        if len(b) < 100:
            return out
        page += 1


def screen_changes(files: list[dict]) -> tuple[list[str], list[str]]:
    """(보호 파일, 실전 자금 관련) — files 는 {'filename','patch'} 목록."""
    prot = [f["filename"] for f in files if match(f["filename"], PROTECTED)]
    live = [f["filename"] for f in files
            if match(f["filename"], LIVE_PATH) or LIVE_TEXT.search(f.get("patch") or "")]
    return prot, live


def set_status(sha: str, ok: bool, desc: str) -> None:
    gh("POST", f"/statuses/{sha}", {"state": "success" if ok else "failure",
                                     "context": "autoloop/checks", "description": desc[:140]})


def workflow_enable(file: str, on: bool) -> None:
    """예약 워크플로 켜기/끄기 (승인 수신기는 승인 대기 PR 이 있을 때만 켠다).

    이미 원하는 상태면 아무것도 안 한다 (꺼진 워크플로를 또 끄면 GitHub 이 403
    "Unable to disable a workflow that is not active" 로 거절함 — 2026-11-15 확인).
    """
    try:
        state = gh("GET", f"/actions/workflows/{file}").get("state", "")
        if (state == "active") == on:
            print(f"{file} 이미 {'켜짐' if on else '꺼짐'} ({state})")
            return
        gh("PUT", f"/actions/workflows/{file}/{'enable' if on else 'disable'}")
        print(f"{file} {'켬' if on else '끔'}")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode()[:300]
        except Exception:
            pass
        print(f"{file} 켜기/끄기 실패: {e} {body}")
    except Exception as e:
        print(f"{file} 켜기/끄기 실패: {e}")


def checks_passed(sha: str) -> bool:
    st = gh("GET", f"/commits/{sha}/statuses?per_page=100")
    mine = [s for s in st if s.get("context") == "autoloop/checks"]
    return bool(mine) and mine[0].get("state") == "success"   # 최신 순


# ---------- 텔레그램 ----------
def tg(method: str, params: dict) -> dict:
    tok = os.environ["TELEGRAM_BOT_TOKEN"]
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/{method}", data=data, timeout=30) as r:
        return json.loads(r.read().decode())


def send(text: str) -> None:
    # AUTOLOOP_WARN: 워크플로가 넘긴 경고 (예: "① 턴 초과(17/15)") — 보고마다 한 줄 덧붙임
    warn = (os.environ.get("AUTOLOOP_WARN") or "").strip(" ,")
    if warn:
        text += "\n⚠️ " + html_escape(warn)
    tg("sendMessage", {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text[:4000],
                       "parse_mode": "HTML", "disable_web_page_preview": "true"})


# ---------- git ----------
def sh(*args: str, check: bool = True) -> str:
    r = subprocess.run(list(args), capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} 실패: {r.stderr.strip()[-500:]}")
    return r.stdout.strip()


def commit_push(paths: list[str], msg: str, branch: str = "main") -> bool:
    sh("git", "config", "user.name", "autoloop-bot")
    sh("git", "config", "user.email", "autoloop-bot@users.noreply.github.com")
    sh("git", "add", "--", *paths)
    if not sh("git", "diff", "--cached", "--name-only"):
        return False
    sh("git", "commit", "-q", "-m", msg)
    for i in range(5):
        if subprocess.run(["git", "pull", "-q", "--rebase", "--autostash", "origin", branch]).returncode == 0 and \
                subprocess.run(["git", "push", "-q", "origin", f"HEAD:{branch}"]).returncode == 0:
            return True
        time.sleep(10 * (i + 1))
    raise RuntimeError("저장(push) 5번 실패")


def html_escape(x) -> str:
    import html
    return html.escape(str(x), quote=False)
