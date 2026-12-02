"""건강검진 + 자동 복구 — 일일 업무가 끝날 때마다 시스템을 점검한다 (2026-11-24 사용자 지시 A, 기준 docs/건강검진_기준.md).

점검 4가지 (AI 호출 없음, 비용 $0)
  1. 실행      : 일일 업무 결론 (success 가 아니면 장애) + 실패한 단계 이름
  2. 데이터 소스: 신호일 특징표·뉴스·애널리스트 결과 파일 유무와 줄 수, 시세 누락(gate_state.px_missing), 신호일 지연
  3. API 비용  : 마지막 사용일 비용이 그 전 7일(사용한 날) 평균의 2배 초과면 경고
  4. 섀도 장부 : shadow_equity·shadow_book·gate_state 형식과 손익 계산 일치, 장부 현금 음수(경고)
등급: 정상 / 경고 / 장애 (하나라도 장애면 장애). 결과는 data/health/latest.json · log.csv, 대시보드 '시스템 상태'.

자동 복구 (장애일 때만)
  마지막 정상·경고 점검 커밋 이후 main 에 들어온 '코드' 커밋(자료·문서만 바뀐 커밋 제외)을 git revert 로 되돌린다.
  - 코드 커밋이 없으면 (데이터 제공처 장애 등) 되돌리지 않고 경보만
  - 봇 커밋·되돌리기 커밋·이미 되돌린 커밋·자동 개발 루프가 감시 중인 머지(autoloop-revert 가 처리)는 건너뜀
  - 워크플로 파일(.github/workflows)을 바꾼 커밋이 있거나 후보가 5개를 넘으면 자동으로 하지 않고 "직접 되돌려 주세요" 경보
  장부(ledger/)·자료(desk/·data/)·문서는 절대 되돌리지 않는다 (기록 보존).

사용법
  python3 scripts/health_check.py                 점검 + 기록 + 경보 + (장애면) 되돌리기 — 워크플로용
  python3 scripts/health_check.py --dry-run       점검 결과만 출력 (기록·경보·되돌리기 없음)
환경 변수 (워크플로가 줌): RUN_CONCLUSION, RUN_ID, RUN_URL, GH_TOKEN, GITHUB_REPOSITORY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import yaml

KST = timezone(timedelta(hours=9))
OUT = Path("data/health")
LEVELS = {"정상": 0, "경고": 1, "장애": 2}

# ── 기준 (docs/건강검진_기준.md 에 고정 — 결과 보기 전, 2026-11-24) ──
COST_RATIO = 2.0          # 마지막 사용일 비용 > 이전 7일 평균 × 2 → 경고
COST_MIN_DAYS = 3         # 비교할 이전 사용일이 3일 미만이면 판단 보류
FEATURE_ROW_RATIO = 0.8   # 특징표 줄 수 < 직전 5개 중앙값 × 0.8 → 경고 (0줄·없음 → 장애)
EQUITY_JUMP_PCT = 10.0    # 하루 자산 변화 ±10% 초과 → 경고
PNL_TOL_USD = 1.0         # 손익 = (청산가 − 진입가) × 수량, 차이 $1 (또는 거래 금액 0.1%) 초과 → 장애
SIGNAL_LAG_BDAYS = 2      # 신호일이 실행일(KST) 기준 2거래일 넘게 늦으면 경고
CASH_FLOOR_USD = 0.0      # 장부 가용 현금 < 0 → 경고 (PR #60 '현금 음수 경보'를 옮김, 2026-11-25 사용자 승인)
MAX_REVERTS = 5           # 되돌릴 커밋이 이보다 많으면 자동으로 하지 않음
DATA_PREFIXES = ("ledger/", "desk/", "data/", "docs/", "reports/", "CLAUDE.md", "README.md")
BOT_AUTHORS = ("hq-bot", "autoloop-bot", "health-bot", "github-actions", "research-bot")


def item(area: str, level: str, msg: str) -> dict:
    return {"area": area, "level": level, "msg": msg}


def overall(items: list[dict]) -> str:
    return max((i["level"] for i in items), key=LEVELS.get, default="정상")


# ---------- 1. 실행 ----------
def failed_steps(run_id: str) -> list[str]:
    """실패한 단계 이름 (가능할 때만 — API 오류면 빈 목록)."""
    tok, repo = os.environ.get("GH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not (tok and repo and run_id):
        return []
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/jobs",
                                     headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            jobs = json.loads(r.read()).get("jobs", [])
    except Exception as ex:  # noqa: BLE001
        print(f"단계 정보 못 읽음: {ex}")
        return []
    return [s["name"] for j in jobs for s in j.get("steps", []) if s.get("conclusion") == "failure"]


def check_run(conclusion: str, steps: list[str]) -> list[dict]:
    if not conclusion:
        return [item("실행", "정상", "수동 점검 (일일 업무 결론 없음)")]
    if conclusion == "success":
        return [item("실행", "정상", "일일 업무 성공")]
    lvl = "경고" if conclusion in ("cancelled", "skipped") else "장애"
    return [item("실행", lvl, f"일일 업무 {conclusion}" + (f" — 실패 단계: {', '.join(steps[:5])}" if steps else ""))]


# ---------- 2. 데이터 소스 ----------
def check_data(root: Path, now_kst: datetime) -> list[dict]:
    out = []
    st_p = root / "ledger/gate_state.json"
    try:
        st = json.loads(st_p.read_text(encoding="utf-8"))
    except Exception:
        return [item("데이터", "장애", "ledger/gate_state.json 을 읽지 못함")]
    sig = str(st.get("signal_date") or "")
    if not sig:
        return [item("데이터", "장애", "gate_state 에 신호일 없음")]
    lag = len(pd.bdate_range(pd.Timestamp(sig) + pd.Timedelta(days=1), pd.Timestamp(now_kst.date()))) - 1
    if lag > SIGNAL_LAG_BDAYS:
        out.append(item("데이터", "경고", f"신호일 {sig} 가 오늘보다 {lag}거래일 늦음"))
    feats = sorted(p for p in (root / "desk/features").glob("????-??-??.csv"))
    cur = root / f"desk/features/{sig}.csv"
    if not cur.exists():
        out.append(item("데이터", "장애", f"특징표 desk/features/{sig}.csv 없음"))
    else:
        n = max(len(cur.read_text(encoding="utf-8").splitlines()) - 1, 0)
        prev = [max(len(p.read_text(encoding="utf-8").splitlines()) - 1, 0) for p in feats if p.stem < sig][-5:]
        med = float(pd.Series(prev).median()) if prev else None
        if n == 0:
            out.append(item("데이터", "장애", f"특징표 {sig} 가 비어 있음"))
        elif med and n < med * FEATURE_ROW_RATIO:
            out.append(item("데이터", "경고", f"특징표 {sig} {n}종목 — 평소({med:.0f})보다 적음"))
    if not (root / f"desk/features/{sig}-news.json").exists():
        out.append(item("데이터", "경고", f"뉴스 desk/features/{sig}-news.json 없음"))
    if not (root / f"desk/agents/{sig}.csv").exists():
        out.append(item("데이터", "경고", f"애널리스트 결과 desk/agents/{sig}.csv 없음 (AI 분석 실패 가능)"))
    miss = st.get("px_missing") or []
    if miss:
        names = ", ".join(str(m.get("ticker", m)) if isinstance(m, dict) else str(m) for m in miss[:8])
        out.append(item("데이터", "경고", f"시세 누락 {len(miss)}종목: {names}"))
    if not out:
        out.append(item("데이터", "정상", f"신호일 {sig} 특징표·뉴스·애널리스트 결과 있음"))
    return out


# ---------- 3. API 비용 ----------
def daily_costs(usage: pd.DataFrame, prices: dict) -> pd.DataFrame:
    """작업 묶음(analyst:* → analyst, 나머지는 작업 이름)·날짜(UTC)별 비용. 열: group, day, usd"""
    if usage.empty:
        return pd.DataFrame(columns=["group", "day", "usd"])
    u = usage.copy()
    u["day"] = u["timestamp_utc"].astype(str).str[:10]
    u["group"] = u["job"].astype(str).str.split(":").str[0]
    p_in = u["model"].map(lambda m: (prices.get(m) or {}).get("input", 0))
    p_out = u["model"].map(lambda m: (prices.get(m) or {}).get("output", 0))
    u["usd"] = pd.to_numeric(u["input_tokens"], errors="coerce").fillna(0) / 1e6 * p_in + \
        pd.to_numeric(u["output_tokens"], errors="coerce").fillna(0) / 1e6 * p_out
    return u.groupby(["group", "day"], as_index=False)["usd"].sum().sort_values(["group", "day"])


def check_cost(costs: pd.DataFrame, today_utc: str | None = None) -> list[dict]:
    """같은 작업끼리 비교: 마지막 사용일 비용 > 그 작업의 이전 7일(사용한 날) 평균 × 2 → 경고.
    주간 회의처럼 가끔 도는 작업이 매일 작업 평균을 끌어올려 오경보 내는 것을 막음 (2026-11-24 과거 재현 26회에서 2건)."""
    if costs.empty:
        return [item("비용", "정상", "API 사용 기록 없음")]
    last_day = costs["day"].max()
    if today_utc and (pd.Timestamp(today_utc) - pd.Timestamp(last_day)).days > 1:
        return [item("비용", "정상", f"최근 API 사용 없음 (마지막 {last_day})")]
    out, notes = [], []
    for g, df in costs.groupby("group"):
        cur = df[df["day"] == last_day]
        if cur.empty:
            continue
        last = float(cur["usd"].sum())
        start = (pd.Timestamp(last_day) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
        prev = df[(df["day"] >= start) & (df["day"] < last_day)]["usd"]
        if len(prev) < COST_MIN_DAYS:
            notes.append(f"{g} ${last:.3f}(비교 보류, 이전 {len(prev)}일)")
            continue
        avg = float(prev.mean())
        if avg > 0 and last > avg * COST_RATIO:
            out.append(item("비용", "경고", f"{last_day} {g} API 비용 ${last:.3f} — 최근 7일 평균 ${avg:.3f} 의 {last / avg:.1f}배"))
        else:
            notes.append(f"{g} ${last:.3f}(7일 평균 ${avg:.3f})")
    return out or [item("비용", "정상", f"{last_day} " + ", ".join(notes))]


# ---------- 4. 섀도 장부 무결성 ----------
def account_usd(root: Path) -> float:
    """firm/gate_rules.yaml 의 account_usd (없으면 100,000 — 게이트 기본값과 같음)."""
    try:
        v = (yaml.safe_load((root / "firm/gate_rules.yaml").read_text(encoding="utf-8")) or {}).get("account_usd")
        return float(v) if v is not None else 100000.0
    except Exception:  # noqa: BLE001
        return 100000.0


def check_ledger(root: Path, prev_book: pd.DataFrame | None = None) -> list[dict]:
    out = []
    eq_p, bk_p = root / "ledger/shadow_equity.csv", root / "ledger/shadow_book.csv"
    try:
        eq = pd.read_csv(eq_p)
        bk = pd.read_csv(bk_p)
    except Exception as ex:  # noqa: BLE001
        return [item("장부", "장애", f"장부 파일을 읽지 못함: {ex}")]
    if eq.empty or bk.empty:
        return [item("장부", "장애", "shadow_equity 또는 shadow_book 이 비어 있음")]
    d = pd.to_datetime(eq["date"], errors="coerce")
    v = pd.to_numeric(eq["equity"], errors="coerce")
    if d.isna().any() or v.isna().any() or (v <= 0).any():
        out.append(item("장부", "장애", "shadow_equity 에 빈 값·잘못된 날짜·0 이하 자산이 있음"))
    elif d.duplicated().any() or not d.is_monotonic_increasing:
        out.append(item("장부", "장애", "shadow_equity 날짜가 중복되거나 순서가 어긋남"))
    else:
        jump = (v.pct_change().abs() * 100).fillna(0)
        if (jump > EQUITY_JUMP_PCT).any():
            j = int(jump.idxmax())
            out.append(item("장부", "경고", f"{eq['date'].iloc[j]} 하루 자산 변화 {jump.iloc[j]:.1f}% (기준 ±{EQUITY_JUMP_PCT:.0f}%)"))
    if bk["id"].duplicated().any():
        out.append(item("장부", "장애", f"shadow_book 거래 번호 중복: {', '.join(bk.loc[bk['id'].duplicated(), 'id'].astype(str)[:3])}"))
    num = {c: pd.to_numeric(bk[c], errors="coerce") for c in ("entry", "exit", "shares", "pnl_usd", "risk_usd", "r_multiple")}
    traded = bk["entry_date"].notna()
    closed = (bk["status"] == "closed") & traded
    bad_close = closed & (num["exit"].isna() | num["pnl_usd"].isna() | bk["exit_date"].isna())
    if bad_close.any():
        out.append(item("장부", "장애", f"청산 거래에 청산가·손익 빈 칸: {', '.join(bk.loc[bad_close, 'id'].astype(str)[:3])}"))
    calc = (num["exit"] - num["entry"]) * num["shares"]
    tol = (num["entry"] * num["shares"] * 0.001).clip(lower=PNL_TOL_USD)
    bad_pnl = closed & ~bad_close & ((calc - num["pnl_usd"]).abs() > tol)
    if bad_pnl.any():
        out.append(item("장부", "장애", f"손익 계산 불일치: {', '.join(bk.loc[bad_pnl, 'id'].astype(str)[:3])}"))
    bad_r = closed & ~bad_close & (num["risk_usd"] > 0) & ((num["pnl_usd"] / num["risk_usd"] - num["r_multiple"]).abs() > 0.02)
    if bad_r.any():
        out.append(item("장부", "경고", f"R 배수 불일치: {', '.join(bk.loc[bad_r, 'id'].astype(str)[:3])}"))
    opn = bk["status"] == "open"
    bad_open = opn & (bk["exit_date"].notna() | ~(num["shares"] > 0))
    if bad_open.any():
        out.append(item("장부", "장애", f"보유 중인데 청산일이 있거나 수량 0: {', '.join(bk.loc[bad_open, 'id'].astype(str)[:3])}"))
    unknown = ~bk["status"].isin(["open", "closed", "pending"])
    if unknown.any():
        out.append(item("장부", "장애", f"알 수 없는 상태 값: {', '.join(bk.loc[unknown, 'status'].astype(str).unique()[:3])}"))
    try:
        st = json.loads((root / "ledger/gate_state.json").read_text(encoding="utf-8"))
        ge = st.get("equity")
        if isinstance(ge, (int, float)) and not v.isna().any() and abs(float(ge) - float(v.iloc[-1])) > 1.0:
            out.append(item("장부", "경고", f"gate_state 자산 ${ge:,.2f} ≠ shadow_equity 마지막 ${v.iloc[-1]:,.2f}"))
    except Exception:  # noqa: BLE001
        out.append(item("장부", "장애", "ledger/gate_state.json 을 읽지 못함"))
    if prev_book is not None and not prev_book.empty:   # 이미 닫힌 거래가 바뀌었는지 (재계산 가능성 → 경고만)
        p = prev_book[prev_book["status"] == "closed"].set_index("id")
        c = bk.set_index("id")
        changed = [i for i in p.index if i in c.index and (
            str(c.at[i, "status"]) != "closed" or
            abs(float(pd.to_numeric(c.at[i, "pnl_usd"], errors="coerce") or 0) -
                float(pd.to_numeric(p.at[i, "pnl_usd"], errors="coerce") or 0)) > 0.01)]
        gone = [i for i in p.index if i not in c.index]
        if changed or gone:
            out.append(item("장부", "경고", f"이미 닫힌 거래가 바뀌거나 사라짐: {', '.join(map(str, (changed + gone)[:4]))}"))
    # 현금 음수 (PR #60 에서 옮김): 가용 현금 = 시작 금액 + 청산 손익 합 − 보유(open) 매수 금액 (게이트 식 gate.equity_curve 와 같음)
    start = account_usd(root)
    held = (num["entry"] * num["shares"])[opn & traded].fillna(0)
    cash = start + float(num["pnl_usd"][closed].fillna(0).sum()) - float(held.sum())
    if cash < CASH_FLOOR_USD:
        out.append(item("장부", "경고", f"장부 현금 음수: {cash:,.0f}달러 (보유 {int((opn & traded).sum())}종목 매수 금액 "
                                         f"{float(held.sum()):,.0f}달러) — 현금보다 많이 산 상태"))
    if not out:
        out.append(item("장부", "정상", f"자산 {len(eq)}일 · 거래 {len(bk)}건 형식·손익 일치"))
    return out


# ---------- 기록·되돌리기 ----------
def git(*a: str, check: bool = True) -> str:
    r = subprocess.run(["git", *a], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(a)}: {r.stderr.strip()[-300:]}")
    return r.stdout.strip()


def last_healthy_sha(log: Path) -> str | None:
    if not log.exists():
        return None
    df = pd.read_csv(log)
    ok = df[df["status"].isin(["정상", "경고"])]
    return str(ok["main_sha"].iloc[-1]) if len(ok) else None


def is_code(files: list[str]) -> bool:
    return any(not f.startswith(DATA_PREFIXES) for f in files)


def plan_revert(commits: list[dict], watched: set[str]) -> tuple[list[dict], str]:
    """commits: 새것부터 [{sha, author, subject, body, files, merge}]. 되돌릴 목록과 '자동 불가' 이유."""
    reverted = {line.split("This reverts commit ")[1].split(".")[0].strip()
                for c in commits for line in c["body"].splitlines() if "This reverts commit " in line}
    todo = [c for c in commits
            if is_code(c["files"]) and not c["author"].startswith(BOT_AUTHORS)
            and not c["subject"].startswith("Revert") and c["sha"] not in reverted
            and not any(c["sha"].startswith(w) or w.startswith(c["sha"]) for w in watched)]
    if any(f.startswith(".github/workflows/") for c in todo for f in c["files"]):
        return todo, "워크플로 파일이 바뀐 커밋이 있어 자동으로 되돌릴 수 없음 (권한상 봇이 못 바꿈)"
    if len(todo) > MAX_REVERTS:
        return todo, f"되돌릴 코드 커밋이 {len(todo)}개라 자동으로 하지 않음 (상한 {MAX_REVERTS})"
    return todo, ""


def commits_since(base: str) -> list[dict]:
    out = []
    for sha in git("rev-list", "--first-parent", f"{base}..HEAD").split():
        parents = git("rev-list", "--parents", "-n", "1", sha).split()[1:]
        files = git("-c", "core.quotepath=off", "diff", "--name-only", f"{parents[0]}", sha).splitlines() if parents else []
        out.append({"sha": sha, "author": git("log", "-1", "--format=%an", sha), "subject": git("log", "-1", "--format=%s", sha),
                    "body": git("log", "-1", "--format=%b", sha), "files": files, "merge": len(parents) > 1})
    return out


def do_revert(todo: list[dict]) -> tuple[bool, str]:
    git("config", "user.name", "health-bot")
    git("config", "user.email", "health-bot@users.noreply.github.com")
    for c in todo:  # 새것부터
        args = ["revert", "--no-edit"] + (["-m", "1"] if c["merge"] else []) + [c["sha"]]
        r = subprocess.run(["git", *args], capture_output=True, text=True)
        if r.returncode != 0:
            subprocess.run(["git", "revert", "--abort"], capture_output=True)
            return False, f"{c['sha'][:7]} 되돌리기 충돌: {r.stderr.strip()[-150:]}"
    return True, ""


def push(msg_files: list[str], msg: str) -> None:
    if msg_files:
        git("add", *msg_files)
        if git("diff", "--cached", "--name-only"):
            git("commit", "-m", msg)
    for _ in range(5):
        if subprocess.run(["git", "pull", "-q", "--rebase", "origin", "main"]).returncode == 0 and \
                subprocess.run(["git", "push", "-q", "origin", "HEAD:main"]).returncode == 0:
            return
    raise RuntimeError("main 에 저장 실패 (5회)")


def send(text: str) -> None:
    try:
        sys.path.insert(0, str(Path(__file__).parent))
        import notify
        notify.send(text)
    except Exception as ex:  # noqa: BLE001 — 알림 실패가 점검을 막지 않게
        print(f"텔레그램 실패: {ex}")


def message(res: dict) -> str:
    icon = {"정상": "✅", "경고": "⚠️", "장애": "🚨"}[res["status"]]
    lines = [f"{icon} <b>건강검진: {res['status']}</b> ({res['checked_kst']})"]
    lines += [f"· [{i['area']}] {i['msg']}" for i in res["items"] if i["level"] != "정상"]
    rv = res.get("revert") or {}
    if rv.get("done"):
        lines.append(f"↩️ 코드 커밋 {len(rv['commits'])}개 자동 되돌림: {', '.join(rv['commits'])} (기준 정상 커밋 {rv['base'][:7]})")
    elif rv.get("reason"):
        lines.append(f"↩️ 되돌리기 안 함: {rv['reason']}")
    if res.get("run_url"):
        lines.append(f"실행 기록: {res['run_url']}")
    import html
    return "\n".join(html.escape(x, quote=False) if not x.startswith(("✅", "⚠️", "🚨")) else x for x in lines)


def run_checks(root: Path, conclusion: str, steps: list[str], now_kst: datetime,
               prev_book: pd.DataFrame | None) -> list[dict]:
    prices = (yaml.safe_load((root / "firm/dashboard.yaml").read_text(encoding="utf-8")) or {}).get("prices_per_mtok", {})
    u_p = root / "ledger/api_usage.csv"
    usage = pd.read_csv(u_p) if u_p.exists() else pd.DataFrame()
    return (check_run(conclusion, steps) + check_data(root, now_kst)
            + check_cost(daily_costs(usage, prices), now_kst.astimezone(timezone.utc).strftime("%Y-%m-%d"))
            + check_ledger(root, prev_book))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="출력만 (기록·경보·되돌리기 없음)")
    a = ap.parse_args()
    root, now = Path("."), datetime.now(timezone.utc)
    conclusion, run_id = os.environ.get("RUN_CONCLUSION", ""), os.environ.get("RUN_ID", "")
    log = OUT / "log.csv"
    base = last_healthy_sha(log)
    prev_book = None
    if base:
        try:
            from io import StringIO
            prev_book = pd.read_csv(StringIO(git("show", f"{base}:ledger/shadow_book.csv")))
        except Exception:  # noqa: BLE001
            prev_book = None
    items = run_checks(root, conclusion, failed_steps(run_id) if conclusion not in ("", "success") else [],
                       now.astimezone(KST), prev_book)
    head = git("rev-parse", "HEAD")
    res = {"checked_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "checked_kst": now.astimezone(KST).strftime("%Y-%m-%d %H:%M"),
           "status": overall(items), "items": items, "run_conclusion": conclusion, "run_url": os.environ.get("RUN_URL", ""),
           "main_sha": head, "revert": None}
    if res["status"] == "장애":
        if not base:
            res["revert"] = {"done": False, "reason": "이전 정상 점검 기록이 없어 기준 커밋을 모름"}
        else:
            watched = {m.get("merge_sha", "") for m in json.loads(Path("ops/autoloop.json").read_text(encoding="utf-8")).get("merged", [])
                       if m.get("status") == "watch"} if Path("ops/autoloop.json").exists() else set()
            todo, why = plan_revert(commits_since(base), watched - {""})
            if not todo:
                res["revert"] = {"done": False, "base": base, "reason": "정상 점검 이후 코드 변경 없음 — 데이터·외부 원인으로 판단"}
            elif why or a.dry_run:
                res["revert"] = {"done": False, "base": base, "commits": [c["sha"][:7] for c in todo],
                                 "reason": why or "연습 실행 (--dry-run)"}
            else:
                ok, err = do_revert(todo)
                res["revert"] = {"done": ok, "base": base, "commits": [c["sha"][:7] for c in todo], "reason": err}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    if a.dry_run:
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "latest.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    new = not log.exists()
    with log.open("a", encoding="utf-8") as f:
        if new:
            f.write("checked_utc,status,main_sha,run_id,run_conclusion,n_warn,n_fail,reverted\n")
        rv = res["revert"] or {}
        f.write(f"{res['checked_utc']},{res['status']},{head},{run_id},{conclusion},"
                f"{sum(i['level'] == '경고' for i in items)},{sum(i['level'] == '장애' for i in items)},"
                f"{' '.join(rv.get('commits', [])) if rv.get('done') else ''}\n")
    git("config", "user.name", "health-bot")
    git("config", "user.email", "health-bot@users.noreply.github.com")
    push([str(OUT / "latest.json"), str(log)], f"건강검진 {res['status']} {res['checked_kst']}")
    if res["status"] != "정상":
        send(message(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
