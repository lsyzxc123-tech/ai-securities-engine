"""대시보드 만들기 — 본사와 세 부서의 성적·실행·비용·일정을 한 페이지로 모은다.

데이터를 모아 JSON으로 만든 뒤 DASHBOARD_PASSWORD로 암호화(AES-GCM, PBKDF2)해서
dashboard/template.html 에 넣고 site/index.html 로 쓴다. 비밀번호가 없으면 만들지 않는다.
(공개 저장소에 올라가는 건 암호문뿐이라, 비밀번호 없이는 내용을 읽을 수 없다)

각 구역은 따로 계산해서, 한 구역이 실패해도 나머지는 그대로 표시된다.
"""
import base64
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import dashboard_folders as DF  # noqa: E402
from home_repo import runs_repo  # noqa: E402

KST = timezone(timedelta(hours=9))
CFG = yaml.safe_load(Path("firm/dashboard.yaml").read_text(encoding="utf-8"))
ROOT = Path("depts")
KNOWN_DEPTS = ["earnings-ai", "chart-ai", "chart-rules", "swing-lab", "analyst-desk"]
LABEL = {"earnings-ai": "실적 발표 AI", "chart-ai": "차트 AI", "chart-rules": "차트 규칙", "swing-lab": "스크리너",
         "analyst-desk": "애널리스트 데스크", "ai-securities": "본사",
         "expanded-desk": "확장 데스크", "trial-ai": "재판 AI"}   # 아직 없는 부서도 이름만 미리 (생기면 자동 표시)
DESC = {"earnings-ai": "실적 발표문을 읽고 20일 방향 예측", "chart-ai": "규칙 후보 중 AI가 최종 Long으로 고른 것",
        "chart-rules": "차트 규칙 조건만 통과한 후보 (AI 판단 전)",
        "swing-lab": "규칙 기반 눌림 스크리너", "analyst-desk": "본사 애널리스트 합의 추천"}
KNOWN_REPOS = ["ai-securities", "earnings-ai", "chart-ai", "swing-lab"]
DATED_CAND = re.compile(r"^\d{4}-\d{2}-\d{2}-")


def all_depts(df: pd.DataFrame | None = None, params: dict | None = None) -> list[str]:
    """알려진 부서 + 채점 장부·가중치·후보 파일에 새로 나타난 부서 (새 부서는 자동으로 추가)."""
    found = set()
    if df is not None and not df.empty and "dept" in df:
        found |= set(df["dept"].dropna().astype(str))
    if params:
        found |= {k[len("weight_"):] for k in params if k.startswith("weight_")}
    for f in Path("desk/candidates").glob("*.csv"):
        if not DATED_CAND.match(f.name):
            found.add(f.stem)
    return KNOWN_DEPTS + sorted(found - set(KNOWN_DEPTS))


def meta(name: str) -> dict:
    """표시 이름·설명: firm/dashboard.yaml 의 departments 설정 > 기본값 > 저장소 이름."""
    extra = (CFG.get("departments") or {}).get(name) or {}
    return {"label": extra.get("label") or LABEL.get(name) or name,
            "desc": extra.get("desc") or DESC.get(name) or "새로 연결된 부서"}


def all_repos() -> list[str]:
    extra = sorted(p.name for p in ROOT.iterdir() if p.is_dir()) if ROOT.exists() else []
    return KNOWN_REPOS + [r for r in extra if r not in KNOWN_REPOS]
DATED = re.compile(r"^(\d{4}-\d{2}-\d{2})\.xlsx$")


# ---------- 공통 ----------
def num(x, nd=2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else round(x, nd)


def section(fn):
    def wrap(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:  # 한 구역 실패가 페이지 전체를 막지 않게
            return {"error": f"{type(e).__name__}: {e}"}
    wrap.__name__ = fn.__name__
    return wrap


def read_csv(p: Path) -> pd.DataFrame:
    return pd.read_csv(p) if p.exists() and p.stat().st_size > 0 else pd.DataFrame()


def records(df: pd.DataFrame, cols: list[str]) -> list[dict]:
    out = []
    for _, r in df.iterrows():
        row = {}
        for c in cols:
            v = r.get(c)
            if isinstance(v, (pd.Timestamp, datetime, date)):
                row[c] = None if pd.isna(v) else pd.Timestamp(v).strftime("%Y-%m-%d")
            elif isinstance(v, bool):
                row[c] = v
            elif pd.api.types.is_number(v):
                row[c] = num(v)
            elif v is None or (not isinstance(v, str) and pd.isna(v)):
                row[c] = None
            else:
                row[c] = str(v)
        out.append(row)
    return out


def today_kst() -> date:
    return datetime.now(KST).date()


def latest_dated(folder: Path, suffix="") -> Path | None:
    files = sorted(p for p in folder.glob(f"*{suffix}.xlsx") if re.match(rf"^\d{{4}}-\d{{2}}-\d{{2}}{suffix}\.xlsx$", p.name))
    return files[-1] if files else None


# ---------- 1. 성적 ----------
@section
def performance() -> dict:
    from improve import evaluate
    params = yaml.safe_load(Path("firm/tunable.yaml").read_text(encoding="utf-8"))
    df = read_csv(Path("ledger/scores.csv"))
    h = int(params["holding_days"])
    desk = {"n": 0, "mean": None, "hit": None, "horizon": h}
    rows = []
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
        r = evaluate(params, df)
        desk.update(n=r["n"], mean=num(r["mean"]), hit=num(r["hit"], 1))
        # 같은 종목 선택으로 절대 수익률과 같은 기간 SPY 수익률 (초과수익 = 추천 − SPY)
        exc, retc = f"ex_{h}", f"ret_{h}"
        if retc in df:
            d = df.copy()
            d["norm"] = d.groupby(["date", "dept"])["score"].rank(pct=True)
            d["contrib"] = d["norm"] * d["dept"].map(lambda x: params.get(f"weight_{x}", 0.0))
            g = d.groupby(["date", "ticker"]).agg(comp=("contrib", "sum"), ex=(exc, "first"), ret=(retc, "first")).reset_index()
            g = g[g["comp"] >= params["min_composite"]].dropna(subset=["ex", "ret"])
            pk = g.sort_values("comp", ascending=False).groupby("date").head(int(params["top_n"]))
            if not pk.empty:
                desk.update(ret=num(pk["ret"].mean()), spy=num((pk["ret"] - pk["ex"]).mean()))
    stale_limit = CFG.get("stale_business_days", 3)
    for d in all_depts(df, params):
        g = df[df["dept"] == d] if not df.empty else pd.DataFrame()
        last = g["date"].max() if not g.empty else None
        stale = None
        if last is not None:
            stale = int(len(pd.bdate_range(last + pd.Timedelta(days=1), pd.Timestamp(today_kst()))) - 1)
        row = {"dept": d, **meta(d), "known": d in KNOWN_DEPTS, "n_cand": len(g),
               "last_date": last.strftime("%Y-%m-%d") if last is not None else None,
               "stale_days": stale, "is_stale": stale is not None and stale > stale_limit,
               "weight": num(params.get(f"weight_{d}"))}
        for hh in (5, 10, 20):
            col = f"ex_{hh}"
            x = g[col].dropna() if not g.empty and col in g else pd.Series(dtype=float)
            row[f"ex{hh}"] = num(x.mean()) if len(x) else None
            row[f"n{hh}"] = int(len(x))
        x10 = g["ex_10"].dropna() if not g.empty and "ex_10" in g else pd.Series(dtype=float)
        row["hit10"] = num((x10 > 0).mean() * 100, 1) if len(x10) else None
        rows.append(row)
    hist = json.loads(Path("firm/history.json").read_text(encoding="utf-8")) if Path("firm/history.json").exists() else []
    changes = [{"date": h_["date"], "text": (f"{h_['param']}: {h_['old']} → {h_['new']}" if h_["type"] == "change"
                                            else f"되돌림: {h_.get('undo')} → {h_.get('to')}")} for h_ in hist[-5:]][::-1]
    return {"desk": desk, "depts": rows, "params": params, "changes": changes}


# ---------- 2. 애널리스트 ----------
@section
def analysts() -> dict:
    from evolve import stats
    limits = yaml.safe_load(Path("firm/limits.yaml").read_text(encoding="utf-8"))
    ev = limits["evolution"]
    reg = json.loads(Path("agents/registry.json").read_text(encoding="utf-8"))
    df = read_csv(Path("ledger/agent_scores.csv"))
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
    rows = []
    order = {"incumbent": 0, "shadow": 1, "retired": 2}
    agents = sorted(reg["agents"], key=lambda a: (order[a["status"]], a.get("retired", "")), reverse=False)
    retired_shown = 0
    for a in agents:
        if a["status"] == "retired":
            retired_shown += 1
            if retired_shown > 4:
                continue
        st = stats(df, a["id"], pd.Timestamp(a["created"]), ev["picks_per_agent"], ev["horizon"]) if not df.empty \
            else {"n": 0, "mean": float("nan"), "hit": float("nan")}
        rows.append({"id": a["id"], "family": a["family"], "style": a["style"], "status": a["status"],
                     "created": a["created"], "n": st["n"], "mean": num(st["mean"]), "hit": num(st["hit"], 1),
                     "note": a.get("retired_reason") or a.get("change_summary") or a.get("rationale") or ""})
    rows.sort(key=lambda r: (order[r["status"]], -(r["mean"] if r["mean"] is not None else -99)))
    flog = reg.get("fission_log", [])[-3:][::-1]
    return {"agents": rows, "horizon": ev["horizon"], "fission": flog}


# ---------- 3. 오늘의 추천 ----------
@section
def picks() -> dict:
    out = {}
    desk_files = sorted(Path("desk/candidates").glob("*-analyst-desk.csv"))
    if desk_files:
        d = read_csv(desk_files[-1])
        day = desk_files[-1].name[:10]
        ag = read_csv(Path(f"desk/agents/{day}.csv"))
        reg = json.loads(Path("agents/registry.json").read_text(encoding="utf-8"))
        style = {a["id"]: a["style"] for a in reg["agents"]}
        rows = []
        for _, r in d.sort_values("score", ascending=False).iterrows():
            by = ag[ag["ticker"] == r["ticker"]] if not ag.empty else pd.DataFrame()
            rows.append({"ticker": r["ticker"], "score": num(r["score"], 1),
                         "agents": [style.get(x, x) for x in by["dept"].tolist()] if not by.empty else [],
                         "reason": str(by.iloc[0]["reason"]) if not by.empty and "reason" in by else ""})
        out["desk"] = {"date": day, "rows": rows}
    out["depts"] = []
    for dept in [d for d in all_depts() if d != "analyst-desk"]:
        df = read_csv(Path(f"desk/candidates/{dept}.csv"))
        item = {"dept": dept, **meta(dept), "date": None, "rows": []}
        if not df.empty:
            last = df["date"].max()
            g = df[df["date"] == last].sort_values("score", ascending=False)
            item.update(date=last, rows=records(g, ["ticker", "score"]))
        out["depts"].append(item)
    return out


# ---------- 4. 실행 현황 ----------
def gh_get(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ai-securities-dashboard"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def parse_ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


@section
def runs() -> dict:
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    start = datetime.now(timezone.utc).replace(day=1).strftime("%Y-%m-%d")
    out, total_min = [], 0
    for repo in all_repos():
        token = os.environ.get("GH_TOKEN") if repo == "ai-securities" else os.environ.get("DEPT_READ_TOKEN")
        if not owner or not token:
            out.append({"repo": repo, "label": meta(repo)["label"], "error": "토큰 없음"})
            continue
        try:
            items, page = [], 1
            while page <= 5:
                q = urllib.parse.urlencode({"per_page": 100, "page": page, "created": f">={start}"})
                d = gh_get(f"https://api.github.com/repos/{owner}/{runs_repo(repo)}/actions/runs?{q}", token)
                batch = d.get("workflow_runs", [])
                items += batch
                if len(batch) < 100:
                    break
                page += 1
        except urllib.error.HTTPError as e:
            msg = "토큰에 Actions 읽기 권한이 없음" if e.code in (403, 404) else f"GitHub 응답 오류 {e.code}"
            out.append({"repo": repo, "label": meta(repo)["label"], "error": msg})
            continue
        except Exception as e:
            out.append({"repo": repo, "label": meta(repo)["label"], "error": f"{type(e).__name__}"})
            continue
        ok = sum(1 for r in items if r.get("conclusion") == "success")
        fail = sum(1 for r in items if r.get("conclusion") in ("failure", "timed_out", "startup_failure"))
        minutes, wf = 0, {}
        for r in items:
            a, b = parse_ts(r.get("run_started_at")), parse_ts(r.get("updated_at"))
            if a and b and r.get("status") == "completed":
                minutes += max(1, math.ceil((b - a).total_seconds() / 60))
            w = wf.setdefault(r.get("name", "?"), {"name": r.get("name", "?"), "count": 0, "last": None})
            w["count"] += 1
            if w["last"] is None or (r.get("created_at") or "") > w["last"]["created_at"]:
                w["last"] = {"created_at": r.get("created_at") or "", "conclusion": r.get("conclusion") or r.get("status")}
        wfs = []
        for w in sorted(wf.values(), key=lambda x: x["last"]["created_at"], reverse=True):
            t = parse_ts(w["last"]["created_at"])
            wfs.append({"name": w["name"], "count": w["count"], "last_result": w["last"]["conclusion"],
                        "last_time": t.astimezone(KST).strftime("%m-%d %H:%M") if t else None})
        total_min += minutes
        out.append({"repo": repo, "label": meta(repo)["label"], "total": len(items), "ok": ok, "fail": fail, "minutes": minutes, "workflows": wfs})
    return {"repos": out, "minutes": total_min, "quota": CFG.get("actions_minutes_quota", 2000),
            "month": start[:7]}


# ---------- 5. 비용 ----------
@section
def costs() -> dict:
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    prices = CFG.get("prices_per_mtok", {})
    items = []

    u = read_csv(Path("ledger/api_usage.csv"))
    if not u.empty:
        def cost(r):
            p = prices.get(r["model"], {"input": 0, "output": 0})
            return r["input_tokens"] / 1e6 * p["input"] + r["output_tokens"] / 1e6 * p["output"]
        u["usd"] = u.apply(cost, axis=1)
        u["group"] = u["job"].astype(str).str.split(":").str[0].map(
            {"analyst": "애널리스트", "improve": "개선 회의", "evolve": "진화 회의", "fission": "분열"}).fillna("기타")
        m = u[u["timestamp_utc"].astype(str).str.startswith(month)]
        detail = ", ".join(f"{k} ${v:.3f}" for k, v in m.groupby("group")["usd"].sum().items())
        items.append({"source": "본사", "month": num(m["usd"].sum(), 3), "total": num(u["usd"].sum(), 3),
                      "calls": int(len(m)), "detail": detail or "이번 달 호출 없음"})
    else:
        items.append({"source": "본사", "month": 0.0, "total": 0.0, "calls": 0, "detail": "아직 호출 기록 없음"})

    ea_m = ea_t = 0.0
    found = False
    for f in sorted((ROOT / "earnings-ai" / "data").glob("*.csv")):
        df = read_csv(f)
        if "cost_usd" not in df:
            continue
        found = True
        c = pd.to_numeric(df["cost_usd"], errors="coerce").fillna(0)
        ea_t += c.sum()
        dcol = next((x for x in ["scored_kst", "scored_at", "accepted_et", "date", "timestamp"] if x in df), None)
        if dcol:
            ea_m += c[df[dcol].astype(str).str.startswith(month)].sum()
    items.append({"source": "실적 발표 AI", "month": num(ea_m, 3) if found else None,
                  "total": num(ea_t, 3) if found else None, "calls": None,
                  "detail": "data 폴더의 cost_usd 합계" if found else "비용 기록 파일을 찾지 못함"})

    sc = ROOT / "chart-ai" / "results" / "scorecard.xlsx"
    if sc.exists():
        s = pd.read_excel(sc, sheet_name="가상매매 요약")
        row = s[s["구분"].astype(str).str.strip() == "전체"]
        r = row.iloc[0] if not row.empty else {}
        items.append({"source": "차트 AI", "month": num(r.get("이번 달 API 비용$"), 3),
                      "total": num(r.get("누적 API 비용$"), 3), "calls": None, "detail": "성적표 기준"})
    else:
        items.append({"source": "차트 AI", "month": None, "total": None, "calls": None, "detail": "성적표를 찾지 못함"})
    items.append({"source": "스크리너", "month": 0.0, "total": 0.0, "calls": None, "detail": "AI 호출 없음 (규칙 기반)"})
    for repo in [r for r in all_repos() if r not in KNOWN_REPOS]:
        m_sum = t_sum = 0.0
        files = 0
        for f in sorted((ROOT / repo).rglob("*.csv"))[:50]:
            if ".git" in f.parts:
                continue
            try:
                df = pd.read_csv(f, nrows=200000)
            except Exception:
                continue
            if "cost_usd" not in df:
                continue
            files += 1
            c = pd.to_numeric(df["cost_usd"], errors="coerce").fillna(0)
            t_sum += c.sum()
            dcol = next((x for x in df.columns if re.search(r"date|time|kst|_at$", str(x), re.I)), None)
            if dcol is not None:
                m_sum += c[df[dcol].astype(str).str.startswith(month)].sum()
        items.append({"source": meta(repo)["label"], "month": num(m_sum, 3) if files else None,
                      "total": num(t_sum, 3) if files else None, "calls": None,
                      "detail": f"cost_usd 기록 {files}개 파일 합계" if files else "비용 기록(cost_usd)을 찾지 못함"})

    month_total = sum(i["month"] or 0 for i in items)
    return {"items": items, "month_total": num(month_total, 3), "month": month}


# ---------- 6. 최근 결정 ----------
def journal_top(path: Path, limit=4) -> dict | None:
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    m = re.search(r"^## (.+)$", text, re.M)
    if not m:
        return None
    body = text[m.end():].split("\n## ", 1)[0]
    lines = [re.sub(r"\*\*", "", l[2:]).strip() for l in body.splitlines() if l.startswith("- **")]
    ai = re.search(r"^AI 분석: (.+)$", body, re.M)
    return {"title": m.group(1), "decisions": lines[:limit], "ai": ai.group(1)[:300] if ai else None}


@section
def memos() -> dict:
    return {"improve": journal_top(Path("reports/개선일지.md")), "evolve": journal_top(Path("reports/진화일지.md"))}


# ---------- 7. 다가오는 일정 ----------
@section
def events() -> list:
    now = datetime.now(timezone.utc)
    t0 = today_kst()
    ev = []

    def nxt(weekdays: set, hh: int, mm: int) -> datetime:
        for i in range(0, 8):
            d = (now + timedelta(days=i)).replace(hour=hh, minute=mm, second=0, microsecond=0)
            if d.weekday() in weekdays and d > now:
                return d
        return now

    for when, title, note in [(nxt({0, 1, 2, 3, 4}, 23, 47), "일일 업무", "분석, 채점, 대시보드 갱신"),
                              (nxt({5}, 2, 0), "주간 개선 회의", "부서 가중치·설정 조정"),
                              (nxt({6}, 12, 0), "주간 진화 회의", "애널리스트 승격·도태·분열")]:
        k = when.astimezone(KST)
        ev.append({"date": k.strftime("%Y-%m-%d"), "time": k.strftime("%H:%M"), "days": (k.date() - t0).days,
                   "title": title, "note": note, "kind": "run"})
    for r in CFG.get("reminders", []) or []:
        d = date.fromisoformat(str(r["date"]))
        if d >= t0:
            ev.append({"date": str(d), "time": None, "days": (d - t0).days, "title": r["title"],
                       "note": r.get("note", ""), "kind": "reminder"})
    f = latest_dated(ROOT / "earnings-ai" / "reports")
    if f:
        h = pd.read_excel(f, sheet_name="보유 현황")
        for _, r in h.iterrows():
            try:
                d = pd.to_datetime(r["매도 예정일"]).date()
            except Exception:
                continue
            if d >= t0:
                ev.append({"date": str(d), "time": None, "days": (d - t0).days,
                           "title": f"{r['종목']} 가상매수 청산 예정", "note": "실적 발표 AI 20거래일 보유 종료",
                           "kind": "trade"})
    return sorted(ev, key=lambda e: (e["days"], e["time"] or ""))[:8]


# ---------- 8. 부서 현장 ----------
@section
def field() -> dict:
    out = {}
    f = latest_dated(ROOT / "earnings-ai" / "reports")
    if f:
        h = pd.read_excel(f, sheet_name="보유 현황")
        cols = [c for c in ["종목", "AI점수", "진입일", "수익률%", "초과수익%", "보유", "매도 예정일"] if c in h]
        hold = records(h, cols)
        for r in hold:
            for c in ("진입일", "매도 예정일"):
                if r.get(c):
                    r[c] = str(r[c])[:10]
        allr = pd.read_excel(f, sheet_name="전체 성적표")
        ex = pd.to_numeric(allr.get("excess%"), errors="coerce").dropna() if "excess%" in allr else pd.Series(dtype=float)
        out["earnings"] = {"date": f.stem, "holdings": hold[:8], "n_total": int(len(allr)),
                           "n_done": int(len(ex)), "ex_mean": num(ex.mean()) if len(ex) else None,
                           "hit": num((ex > 0).mean() * 100, 1) if len(ex) else None}
    sc = ROOT / "chart-ai" / "results" / "scorecard.xlsx"
    if sc.exists():
        s = pd.read_excel(sc, sheet_name="가상매매 요약")
        row = s[s["구분"].astype(str).str.strip() == "전체"]
        r = row.iloc[0] if not row.empty else {}
        out["chart"] = {k: num(r.get(v)) for k, v in
                        [("n", "건수"), ("hit", "승률%"), ("mean", "평균 수익률%"), ("median", "중앙값 수익률%"),
                         ("ex", "SPY 대비 초과%p"), ("mdd", "최대 손실%")]}
        try:
            dd = pd.read_excel(sc, sheet_name="낙폭 비교 (vs SPY)")
            out["chart"]["drawdown"] = records(dd, ["구분", "총수익률%", "최대 낙폭(MDD)%"])
        except Exception:
            pass
    sw = {}
    rot = sorted((ROOT / "swing-lab" / "results" / "rotation").glob("*_rotation.xlsx"))
    if rot:
        sw["rotation"] = {"date": rot[-1].name[:10],
                          "rows": records(pd.read_excel(rot[-1], sheet_name="요약"), ["전략", "CAGR(%)", "MaxDD(%)", "Sharpe"])}
    bt = sorted((ROOT / "swing-lab" / "results" / "backtest").glob("*_backtest.xlsx"))
    if bt:
        sw["backtest"] = {"date": bt[-1].name[:10],
                          "rows": records(pd.read_excel(bt[-1], sheet_name="요약"), ["구분", "CAGR(%)", "MaxDD(%)", "Sharpe"])}
    out["swing"] = sw
    return out


# ---------- 9. 통제 게이트 ----------
SHORT = {"earnings-ai": "실적 AI"}   # 경고 문구용 짧은 이름 (없으면 대시보드 표시 이름)


def _dept_dates(sig: str) -> dict[str, str]:
    """부서별로 신호일 이하 가장 최근 후보 날짜 (desk/candidates 의 모든 파일, gate.make_tickets 와 같은 범위)."""
    out = {}
    for f in Path("desk/candidates").glob("*.csv"):
        if f.stat().st_size == 0:
            continue
        try:
            c = pd.read_csv(f, usecols=["date", "dept"])
        except Exception:
            continue
        c["date"] = pd.to_datetime(c["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        c = c[c["date"].notna() & (c["date"] <= sig)]
        for dept, d in c.groupby("dept")["date"].max().items():
            out[dept] = max(d, out.get(dept, d))
    return out


def desk_lag() -> dict | None:
    """게이트가 그날 애널리스트 추천을 제대로 못 쓴 날 (표시만, 2026-11-11 추가).

    판정 로직은 건드리지 않고 이미 저장된 파일만 읽는다. 게이트(gate.make_tickets)와 같은 조건으로 따진다:
    가중치 > 0 인 부서 중, 신호일과의 차이가 gate_rules tickets.max_lag_bdays 이하인 최신 후보만 쓰인다.
    반환
      {"signal", "used": 이전 추천일}            — 그날 추천이 없어 이전 날짜 추천으로 판정한 날
      {"signal", "used": None, "only": "실적 AI"} — 애널리스트 추천을 아예 안 쓰고 다른 부서 후보만으로 판정한 날
      None — 그날 추천을 썼거나, 애널리스트 가중치가 0 (설정상 원래 안 씀)
    """
    st_p = Path("ledger/gate_state.json")
    if not st_p.exists():
        return None
    sig = json.loads(st_p.read_text(encoding="utf-8")).get("signal_date")
    if not sig:
        return None
    params = yaml.safe_load(Path("firm/tunable.yaml").read_text(encoding="utf-8")) or {}
    if float(params.get("weight_analyst-desk", 0) or 0) <= 0:
        return None
    rules = yaml.safe_load(Path("firm/gate_rules.yaml").read_text(encoding="utf-8")) or {}
    max_lag = int(((rules.get("tickets") or {}).get("max_lag_bdays", 1)))
    lag = lambda d: len(pd.bdate_range(d, sig)) - 1
    dates = _dept_dates(sig)
    used = dates.get("analyst-desk")
    if used == sig:
        return None
    if used and lag(used) <= max_lag:
        return {"signal": sig, "used": used}
    others = sorted(d for d, dt in dates.items() if d != "analyst-desk"
                    and float(params.get(f"weight_{d}", 0) or 0) > 0 and lag(dt) <= max_lag)
    return {"signal": sig, "used": None,
            "only": ", ".join(SHORT.get(d) or meta(d)["label"] for d in others) or "다른 부서"}


@section
def gate() -> dict:
    st_path = Path("ledger/gate_state.json")
    if not st_path.exists():
        return {"ready": False}
    st = json.loads(st_path.read_text(encoding="utf-8"))
    rules = yaml.safe_load(Path("firm/gate_rules.yaml").read_text(encoding="utf-8"))
    tickets = sorted(Path("desk/tickets").glob("*.csv"))
    today = []
    if tickets:
        t = read_csv(tickets[-1])
        today = records(t, [c for c in ["ticker", "decision", "fails", "warns", "depts", "entry_plan", "stop_plan",
                                         "target_plan", "shares_plan", "risk_usd", "sector"] if c in t])
    b = read_csv(Path("ledger/shadow_book.csv"))
    live, closed, live_total = [], [], None
    stats = {"n": 0, "win": None, "avg_r": None, "pnl": 0.0}
    if not b.empty:
        lv = b[b["status"].isin(["open", "pending"])]
        live = records(lv, ["ticker", "status", "entry_date", "entry", "stop", "target", "shares", "last", "sector"])
        for x in live:   # 보유 표 기본 칸: 매수 금액·평가 금액 (진입 대기는 아직 안 샀으므로 빈칸)
            held = x.get("status") == "open" and isinstance(x.get("shares"), (int, float))
            x["cost"] = num(x["entry"] * x["shares"]) if held and isinstance(x.get("entry"), (int, float)) else None
            x["value"] = num(x["last"] * x["shares"]) if held and isinstance(x.get("last"), (int, float)) else None
        op = [x for x in live if x.get("status") == "open"]
        live_total = {"shares": num(sum(x["shares"] or 0 for x in op), 0),
                      "cost": num(sum(x["cost"] or 0 for x in op)),
                      # 현재가가 없으면 매수가로 평가 (섀도 매수 현황과 같은 규칙)
                      "value": num(sum((x["value"] if x["value"] is not None else (x["cost"] or 0)) for x in op)),
                      "no_price": sum(1 for x in op if x["value"] is None)}
        cl = b[(b["status"] == "closed") & b["pnl_usd"].notna()]
        closed = records(cl.sort_values("exit_date", ascending=False).head(6),
                         ["ticker", "entry_date", "exit_date", "exit_reason", "pnl_usd", "r_multiple"])
        if not cl.empty:
            pnl = pd.to_numeric(cl["pnl_usd"], errors="coerce")
            stats = {"n": int(len(cl)), "win": num((pnl > 0).mean() * 100, 1),
                     "avg_r": num(pd.to_numeric(cl["r_multiple"], errors="coerce").mean()), "pnl": num(pnl.sum()),
                     "payoff": num(pnl[pnl > 0].mean() / -pnl[pnl < 0].mean()) if (pnl > 0).any() and (pnl < 0).any() else None,
                     "pf": num(pnl[pnl > 0].sum() / -pnl[pnl < 0].sum()) if (pnl < 0).any() else None}
    eq = read_csv(Path("ledger/shadow_equity.csv"))
    curve = [num(x) for x in eq["equity"].tail(90)] if not eq.empty else []
    log = read_csv(Path("ledger/gate_log.csv"))
    reasons = {}
    if not log.empty and "fails" in log:
        for f in log["fails"].dropna().astype(str):
            for x in f.split(" | "):
                k = re.split(r"\s*[(:$\d]", x, maxsplit=1)[0].strip()
                k = {"주가": "최소 주가 미달", "거래대금": "거래대금 부족", "이미 보유·진입 대기 중": "중복 진입"}.get(k, k)
                if k:
                    reasons[k] = reasons.get(k, 0) + 1
    top_reasons = sorted(reasons.items(), key=lambda kv: -kv[1])[:6]
    return {"ready": True, "mode": st.get("mode"), "halted": st.get("halted"), "reasons": st.get("reasons", []),
            "regime": st.get("regime"), "start_date": st.get("start_date"),
            "account_ret_pct": st.get("account_ret_pct"), "spy_ret_pct": st.get("spy_ret_pct"),
            "equity": num(st.get("equity", rules["account_usd"])), "account": rules["account_usd"],
            "day_pct": st.get("day_pct"), "week_pct": st.get("week_pct"), "dd_pct": st.get("dd_pct"), "perf": st.get("perf"),
            "px_missing": st.get("px_missing") or [],
            "desk_lag": desk_lag(),
            "signal_date": st.get("signal_date"), "today": today, "live": live, "live_total": live_total, "closed": closed,
            "stats": stats, "curve": curve, "top_reasons": top_reasons,
            "n_judged": int(len(log)) if not log.empty else 0,
            "n_pass": int((log["decision"] == "통과").sum()) if not log.empty else 0}


# ---------- 9-1. 섀도(가상) 매수 현황 ----------
@section
def shadow_buys() -> dict:
    """게이트 가상 장부(ledger/shadow_book.csv)에서 실제로 '산' 거래만 모아 보여준다 (주문 없음).

    추천 부서 칸은 장부의 depts 를 그대로 나눠 쓴다 → 확장 데스크·재판 AI 등 새 부서가 장부에 생기면 자동으로 표시.
    표시 이름은 firm/dashboard.yaml departments > LABEL > 부서 이름 순.
    """
    b = read_csv(Path("ledger/shadow_book.csv"))
    month = today_kst().strftime("%Y-%m")
    if b.empty:
        return {"ready": False, "month": month}
    b = b[b["entry_date"].notna() & pd.to_numeric(b["entry"], errors="coerce").notna()].copy()  # 진입 취소·대기 제외

    def dept_labels(x) -> list[str]:
        names = [d.strip() for d in str(x).replace("|", ",").split(",") if d.strip() and str(x) != "nan"]
        return [meta(d)["label"] for d in names]

    def ret(r, px_col: str):
        e, x = pd.to_numeric(r.get("entry"), errors="coerce"), pd.to_numeric(r.get(px_col), errors="coerce")
        return num((x / e - 1) * 100) if pd.notna(e) and pd.notna(x) and e > 0 else None

    def amount(r, px_col: str):
        """종목별 금액 = 가격 × 주식 수. 가격이 없으면 빈칸."""
        px, n = pd.to_numeric(r.get(px_col), errors="coerce"), pd.to_numeric(r.get("shares"), errors="coerce")
        return num(px * n) if pd.notna(px) and pd.notna(n) else None

    hold = b[b["status"] == "open"].sort_values(["entry_date", "ticker"], ascending=[False, True])
    held = [{"ticker": r["ticker"], "shares": num(r.get("shares"), 0), "entry_date": str(r["entry_date"])[:10],
             "entry": num(r.get("entry")), "last": num(r.get("last")), "ret_pct": ret(r, "last"),
             "cost": amount(r, "entry"), "value": amount(r, "last"),
             "depts": dept_labels(r.get("depts"))} for _, r in hold.iterrows()]
    cl = b[b["status"] == "closed"].sort_values(["exit_date", "ticker"], ascending=[False, True])
    closed = [{"ticker": r["ticker"], "shares": num(r.get("shares"), 0), "entry_date": str(r["entry_date"])[:10],
               "exit_date": str(r.get("exit_date") or "")[:10], "ret_pct": ret(r, "exit"),
               "reason": None if pd.isna(r.get("exit_reason")) else str(r.get("exit_reason")),
               "depts": dept_labels(r.get("depts"))} for _, r in cl.head(20).iterrows()]
    # 금액 요약. 현금 = 시작 계좌 + 청산 손익 합 − 보유 종목 매수 금액 (게이트 equity_curve 와 같은 계산)
    #   현재가가 없는 보유 종목은 매수가로 평가하고 개수를 따로 알린다 (숫자를 지어내지 않음)
    account = float(yaml.safe_load(Path("firm/gate_rules.yaml").read_text(encoding="utf-8"))["account_usd"])
    sh = pd.to_numeric(hold["shares"], errors="coerce").fillna(0)
    ent = pd.to_numeric(hold["entry"], errors="coerce")
    lst = pd.to_numeric(hold["last"], errors="coerce")
    cost = float((ent * sh).sum())
    value = float((lst.fillna(ent) * sh).sum())
    realized = float(pd.to_numeric(cl["pnl_usd"], errors="coerce").fillna(0).sum())
    cash = account + realized - cost
    total = cash + value
    money = {"account": num(account), "cost": num(cost), "value": num(value), "pnl": num(value - cost),
             "pnl_pct": num((value / cost - 1) * 100) if cost > 0 else None, "cash": num(cash), "total": num(total),
             "invested_pct": num(value / total * 100, 1) if total > 0 else None,
             "realized": num(realized), "no_price": int(lst.isna().sum())}
    return {"ready": True, "month": month, "n_holding": len(held), "money": money,
            "n_month": int(b["entry_date"].astype(str).str.startswith(month).sum()), "n_total": int(len(b)),
            "held": held, "closed": closed, "n_closed": int(len(cl))}


# ---------- 10. 과거 리허설 ----------
@section
def rehearsal() -> dict:
    p = Path("ledger/rehearsal_summary.json")
    if not p.exists():
        return {"ready": False}
    d = json.loads(p.read_text(encoding="utf-8"))
    eq = read_csv(Path("ledger/rehearsal/equity.csv"))
    d["curve_gated"] = [num(x) for x in eq["equity_gated"].dropna().tail(120)] if "equity_gated" in eq else []
    d["curve_ungated"] = [num(x) for x in eq["equity_ungated"].dropna().tail(120)] if "equity_ungated" in eq else []
    d["ready"] = True
    return d


@section
def autoloop() -> dict:
    """자동 개발 루프 현황 — 비밀값(토큰·chat ID 등)은 넣지 않는다. 필요한 칸만 골라서 옮긴다."""
    st_p = Path("ops/autoloop.json")
    if not st_p.exists():
        return {"ready": False}
    st = json.loads(st_p.read_text(encoding="utf-8"))
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    pending = [{"pr": int(n), "title": str(r.get("title", ""))[:80],
                "reported": str(r.get("reported_utc", ""))[:16].replace("T", " ")}
               for n, r in sorted(st.get("reports", {}).items(), key=lambda kv: int(kv[0]))]
    log = json.loads(Path("research/log.json").read_text(encoding="utf-8")) if Path("research/log.json").exists() else {}
    rows = log.get("prior", []) + log.get("experiments", [])
    exps = [{"id": e.get("id"), "date": str(e.get("date_utc", ""))[:10], "variants": e.get("variants_tried"),
             "result": e.get("result"), "detail": str(e.get("detail", ""))[:160]} for e in rows][-8:]
    rcfg = st.get("research", {})
    research = {"month_count": sum(1 for e in log.get("experiments", []) if str(e.get("date_utc", "")).startswith(month)),
                "monthly_max": rcfg.get("monthly_max", 4), "cost_cap_usd": rcfg.get("cost_cap_usd", 2.0),
                "total_experiments": len(rows), "total_variants": sum(int(e.get("variants_tried") or 0) for e in rows),
                "passed": sum(1 for e in rows if e.get("result") == "합격"),
                "failed": sum(1 for e in rows if str(e.get("result", "")).startswith("불합격")),
                "errors": sum(1 for e in rows if e.get("result") == "오류"), "recent": exps[::-1]}
    sh = json.loads(Path("research/shadow.json").read_text(encoding="utf-8")) if Path("research/shadow.json").exists() else []
    shadows = [{"id": x.get("id"), "title": str(x.get("title", ""))[:60], "status": x.get("status"), "start": x.get("start"),
                "week": (x.get("last") or {}).get("week"), "weeks": x.get("weeks"),
                "metrics": {k: num(v) for k, v in ((x.get("last") or {}).get("metrics") or {}).items()
                            if isinstance(v, (int, float))}} for x in sh]
    c = read_csv(Path("ledger/autoloop_cost.csv"))
    dev = {"inspector": 0.0, "researcher": 0.0}
    if not c.empty:
        c = c[c["timestamp_utc"].astype(str).str.startswith(month)]
        for job in dev:
            dev[job] = num(pd.to_numeric(c.loc[c["job"] == job, "cost_usd"], errors="coerce").fillna(0).sum(), 3)
    b = st.get("budget", {})
    api, act = b.get("api", {}), b.get("actions", {})
    return {"ready": True, "enabled": bool(st.get("enabled", True)), "mode": st.get("mode"),
            "start_date": st.get("start_date"),
            "paused": [str(st[k]) for k in ("budget_paused", "inspector_paused", "researcher_paused") if st.get(k)],
            "pending": pending, "research": research, "shadows": shadows,
            "dev_cost": {"month": month, "inspector": dev["inspector"], "researcher": dev["researcher"],
                         "total": num(dev["inspector"] + dev["researcher"], 3)},
            "budget": {"month": b.get("month"), "api_total": num(api.get("total")), "api_cap": num(b.get("api_cap_usd")),
                       "actions_min": act.get("total"), "actions_quota": b.get("actions_quota_min"),
                       "actions_unknown": act.get("unknown", []), "updated": str(b.get("updated_utc", ""))[:16]}}


@section
def health() -> dict:
    """시스템 상태 (건강검진 scripts/health_check.py 의 마지막 결과). 일일 업무 직후에 돌기 때문에 이 화면은 직전 점검 결과를 보여 준다."""
    p = Path("data/health/latest.json")
    if not p.exists():
        return {"ready": False}
    d = json.loads(p.read_text(encoding="utf-8"))
    rv = d.get("revert") or {}
    return {"ready": True, "status": d.get("status"), "checked_kst": d.get("checked_kst"),
            "items": [{"area": i.get("area"), "level": i.get("level"), "msg": str(i.get("msg", ""))[:200]} for i in d.get("items", [])],
            "reverted": rv.get("commits", []) if rv.get("done") else [], "revert_note": str(rv.get("reason") or "")[:200]}


# ---------- 11. 폴더형 화면의 새 구역 (scripts/dashboard_folders.py, 2026-11-23) ----------
@section
def floor() -> dict:
    return DF.floor()


@section
def court() -> dict:
    return DF.court()


@section
def league() -> dict:
    return DF.league()


@section
def risk() -> dict:
    return DF.risk()


@section
def research() -> dict:
    return DF.research()


@section
def ops() -> dict:
    return DF.ops()


@section
def devlog() -> dict:
    return DF.devlog()


@section
def attrib() -> dict:
    return DF.attrib()


@section
def actlog() -> dict:
    return DF.actlog()


# ---------- 암호화·출력 ----------
def encrypt(text: str, password: str) -> dict:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    salt, iv, it = os.urandom(16), os.urandom(12), 310_000
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=it).derive(password.encode())
    ct = AESGCM(key).encrypt(iv, text.encode(), None)
    b64 = lambda b: base64.b64encode(b).decode()
    return {"v": 1, "salt": b64(salt), "iv": b64(iv), "it": it, "ct": b64(ct)}


TOKEN_KEY = re.compile(r"(^|_)token$", re.I)


def assert_no_tokens(obj, path="data") -> None:
    """공개 사이트에 싣는 자료(암호화 전)에 토큰 칸이 있으면 게시를 멈춘다.

    2026-12-06: '지금 갱신' 버튼이 실행 토큰을 페이지 자료에 넣던 구조를 없앴다.
    비밀번호만 알면 토큰을 꺼낼 수 있고, 예전 게시본은 누구나 저장해 둘 수 있었기 때문.
    """
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and TOKEN_KEY.search(k) and v:
                raise SystemExit(f"게시 중단: 공개 자료에 토큰 칸이 있음 ({path}.{k})")
            assert_no_tokens(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            assert_no_tokens(v, f"{path}[{i}]")


def build(pw: str = "") -> dict:
    return {"generated_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
            "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "trigger": None,   # 갱신 버튼 없음 (토큰을 페이지에 싣지 않음, 2026-12-06)
            "performance": performance(), "analysts": analysts(), "picks": picks(), "runs": runs(),
            "costs": costs(), "memos": memos(), "events": events(), "field": field(), "gate": gate(), "shadow_buys": shadow_buys(), "rehearsal": rehearsal(),
            "autoloop": autoloop(), "floor": floor(), "court": court(), "league": league(), "risk": risk(),
            "research": research(), "ops": ops(), "devlog": devlog(), "health": health(),
            "attrib": attrib(), "actlog": actlog()}


def assemble(html: str) -> str:
    """폴더형 화면 코드(dashboard/folders.css·folders.js)를 템플릿에 그대로 끼워 넣는다 (데이터 아님, 암호화 대상 아님).
    암호문(PAYLOAD)은 그 뒤에 넣는다 → 화면 코드 안의 글자가 암호문 자리를 건드리지 않음."""
    for mark, f in (("/*__FOLDERS_CSS__*/", "dashboard/folders.css"), ("/*__FOLDERS_JS__*/", "dashboard/folders.js")):
        p = Path(f)
        html = html.replace(mark, p.read_text(encoding="utf-8") if p.exists() else "")
    return html


def main() -> None:
    pw = os.environ.get("DASHBOARD_PASSWORD", "")
    if len(pw) < 8:
        print("DASHBOARD_PASSWORD가 없거나 8자 미만 — 암호화 없이는 만들지 않음 (게시 생략)")
        return
    data = build(pw)
    assert_no_tokens(data)
    errors = [k for k, v in data.items() if isinstance(v, dict) and "error" in v]
    payload = json.dumps(encrypt(json.dumps(data, ensure_ascii=False), pw))
    html = assemble(Path("dashboard/template.html").read_text(encoding="utf-8")).replace("/*__PAYLOAD__*/null", payload)
    Path("site").mkdir(exist_ok=True)
    Path("site/index.html").write_text(html, encoding="utf-8")
    if len(pw) < 16:
        print("권장: DASHBOARD_PASSWORD를 16자 이상으로 바꾸면 더 안전합니다")
    print(f"대시보드 생성 완료 ({len(html) // 1024}KB, 갱신 버튼 없음)" + (f" — 실패한 구역: {', '.join(errors)}" if errors else ""))


if __name__ == "__main__":
    main()
