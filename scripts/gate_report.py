"""게이트 점검 보고서 초안 만들기 (읽기 전용, AI 호출 없음, 비용 $0).

기준: docs/게이트_2주점검_기준.md + 보완 1~5. 기준 문서의 항목 순서(1-1 ~ 4절)대로 숫자를 채운 초안을 만든다.
**판정(맨 위 결론)은 사람이 확인한 뒤 확정한다.** 도구는 숫자와 근거만 채우고, 자동 확인 못 한 항목은 '수동 확인'으로 남긴다.
장부·게이트·규칙 파일은 바꾸지 않는다. 주간 요약(scripts/weekly_summary.py)의 집계 함수를 그대로 쓴다.

사용법
  python scripts/gate_report.py --start=2026-11-11 --end=2026-11-24 [--title=재점검] [--out=reports/파일.md] [--exclude=장부id,…]
  (--exclude: 5절 ① 에서 뺄 오류 거래의 장부 id)
  (--out 이 없으면 화면에만 출력)
"""
import json
import math
import os
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import gate as G  # noqa: E402
from home_repo import runs_repo  # noqa: E402
import market_calendar as MC  # noqa: E402
import weekly_summary as W  # noqa: E402

PROTECTED = ["firm/gate_rules.yaml", "firm/limits.yaml"]
BOT_AUTHORS = {"hq-bot", "github-actions[bot]"}
TOL_USD = 1.0          # 1-3 건당 위험 반올림 허용
COST_BUDGET = 3.0      # 1-2 기간 합계 예산 ($)


def fmt(v, nd=2, unit="%"):
    return "–" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:+.{nd}f}{unit}"


# ---------- 1-1. 운영 오류 ----------
def run_failures(start: str, end: str) -> tuple[list[str], list[str], list[str]]:
    """(정기 작업 실패, 일회성 실패, 확인 못 한 저장소). 기간 = 실행 시작일(미국 동부) start~end. 분류는 주간 요약과 같다."""
    from dashboard import all_repos, gh_get, parse_ts
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    ops, oneoff, unknown = [], [], []
    for repo in all_repos():
        token = os.environ.get("GH_TOKEN") if repo == "ai-securities" else os.environ.get("DEPT_READ_TOKEN")
        if not owner or not token:
            unknown.append(repo)
            continue
        try:
            q = urllib.parse.urlencode({"per_page": 100, "created": f"{start}..{(pd.Timestamp(end) + pd.Timedelta(days=1)):%Y-%m-%d}"})
            runs = gh_get(f"https://api.github.com/repos/{owner}/{runs_repo(repo)}/actions/runs?{q}", token).get("workflow_runs", [])
        except Exception:
            unknown.append(repo)
            continue
        for r in runs:
            if r.get("conclusion") not in ("failure", "timed_out", "startup_failure"):
                continue
            t = parse_ts(r.get("created_at"))
            day = t.astimezone(W.ET).strftime("%Y-%m-%d") if t else None
            if day and not (start <= day <= end):
                continue
            how = "예약 실행" if r.get("event") == "schedule" else "수동 실행"
            item = f"{repo} '{r.get('name')}' ({day} {how}, run {r.get('id')})"
            (ops if W.is_ops(repo, r) else oneoff).append(item)
    return ops, oneoff, unknown


def missing_days(eq: pd.Series, days: list[pd.Timestamp]) -> list[str]:
    """미국 거래일인데 자산 기록이 없는 날."""
    return [d.strftime("%Y-%m-%d") for d in days if d not in eq.index]


# ---------- 1-2. 비용 ----------
def api_cost(start: str, end: str) -> tuple[float, list[str], list[str]]:
    """(본사 API 비용, 하루 호출 상한 도달일, 메모). 단가는 firm/dashboard.yaml (주간 요약과 같음)."""
    prices = yaml.safe_load(Path("firm/dashboard.yaml").read_text(encoding="utf-8")).get("prices_per_mtok", {})
    u_p = Path("ledger/api_usage.csv")
    if not u_p.exists():
        return 0.0, [], ["본사 API 기록 없음"]
    u = pd.read_csv(u_p)
    d = u["timestamp_utc"].astype(str).str[:10]
    u = u[(d >= start) & (d <= end)]
    usd = sum(r.input_tokens / 1e6 * prices.get(r.model, {}).get("input", 0)
              + r.output_tokens / 1e6 * prices.get(r.model, {}).get("output", 0) for r in u.itertuples())
    cap = yaml.safe_load(Path("firm/limits.yaml").read_text(encoding="utf-8"))["ai"]["daily_call_cap"]
    per_day = u["timestamp_utc"].astype(str).str[:10].value_counts()
    notes = []
    c_p = W.ROOT / "chart-ai" / "results" / "api_usage.csv"
    if c_p.exists():
        c = pd.read_csv(c_p)
        c = c[(c["date"].astype(str) >= start) & (c["date"].astype(str) <= end)]
        usd_c = float(c[c["kind"] == "daily"]["cost_usd"].sum())
        other = float(c[c["kind"] != "daily"]["cost_usd"].sum())
        notes.append(f"차트 AI 운영비 ${usd_c:.2f} 포함" + (f" (일회성 ${other:.2f}는 따로, 예산 밖)" if other else ""))
        usd += usd_c
    else:
        notes.append("차트 AI 비용 기록 못 읽음 — 수동 확인 (depts/chart-ai 없음)")
    return round(usd, 2), sorted(per_day[per_day >= cap].index), notes


# ---------- 1-3. 규칙 위반 ----------
def equity_before(eq: pd.Series, day: str, account: float) -> float:
    prev = eq[eq.index < pd.Timestamp(day)]
    return float(prev.iloc[-1]) if len(prev) else account


def rule_violations(book: pd.DataFrame, eq: pd.Series, rules: dict, start: str, end: str) -> tuple[list[str], list[str]]:
    """(위반, 메모). 기간 안 진입 건과 기간 중 매일의 보유 상태를 firm/gate_rules.yaml 로 다시 검사한다."""
    risk, comp = rules["risk"], rules["compliance"]
    acct = float(rules["account_usd"])
    cost_start = str((rules.get("costs") or {}).get("start_date") or "")
    bad, notes = [], []
    b = book[book["entry_date"].notna()].copy()
    ent = b[(b["entry_date"].astype(str) >= start) & (b["entry_date"].astype(str) <= end)]
    for _, r in ent.iterrows():
        base = equity_before(eq, r["entry_date"], acct) if cost_start and str(r["entry_date"]) >= cost_start else acct
        sc = float(r["risk_scale"]) if pd.notna(r.get("risk_scale")) else 1.0
        lim = base * risk["risk_per_trade_pct"] / 100 * sc + TOL_USD
        if float(r["risk_usd"]) > lim:
            bad.append(f"{r['ticker']} {r['entry_date']}: 건당 위험 ${float(r['risk_usd']):,.2f} > 한도 ${lim:,.2f}")
        amt = float(r["entry"]) * float(r["shares"])
        if amt > base * risk["max_position_pct"] / 100 + TOL_USD:
            bad.append(f"{r['ticker']} {r['entry_date']}: 매수 금액 ${amt:,.0f} > 계좌의 {risk['max_position_pct']}%")
        if r["ticker"] in set(comp.get("restricted") or []):
            bad.append(f"{r['ticker']} {r['entry_date']}: 금지 종목 진입")
        prev = b[(b["ticker"] == r["ticker"]) & b["exit_date"].notna() & (b["exit_date"].astype(str) < str(r["entry_date"]))]
        if not prev.empty:
            gap = MC.count(prev["exit_date"].max(), r["signal_date"])   # 게이트와 같은 달력 (2026-11-29)
            if gap < comp["reentry_cooldown_days"]:
                bad.append(f"{r['ticker']} {r['entry_date']}: 재진입 금지 기간 중 진입 ({gap}/{comp['reentry_cooldown_days']}거래일)")
    for day in sorted(set(eq.index[(eq.index >= pd.Timestamp(start)) & (eq.index <= pd.Timestamp(end))])):
        ds = day.strftime("%Y-%m-%d")
        held = b[(b["entry_date"].astype(str) <= ds) & (b["exit_date"].isna() | (b["exit_date"].astype(str) > ds))]
        if len(held) > risk["max_positions"]:
            bad.append(f"{ds}: 동시 보유 {len(held)}종목 > {risk['max_positions']}")
        top = held["sector"].value_counts()
        for sec, n in top[top > risk["max_per_sector"]].items():
            bad.append(f"{ds}: 섹터 {sec} {n}종목 > {risk['max_per_sector']}")
        orisk = float(pd.to_numeric(held["risk_usd"], errors="coerce").fillna(0).sum())
        e = equity_before(eq, ds, acct)
        if orisk / e * 100 > risk["max_open_risk_pct"] + 0.005:
            bad.append(f"{ds}: 열린 위험 {orisk / e * 100:.2f}% > {risk['max_open_risk_pct']}%")
    bad += protected_changes(start, end)
    try:
        lim = yaml.safe_load(Path("firm/limits.yaml").read_text(encoding="utf-8"))["params"]
        tun = yaml.safe_load(G.TUNABLE.read_text(encoding="utf-8"))
        for k, v in tun.items():
            rg = lim.get(k)
            if isinstance(rg, dict) and "min" in rg and not (rg["min"] <= float(v) <= rg["max"]):
                bad.append(f"설정 {k}={v} 이 허용 범위 {rg['min']}~{rg['max']} 밖")
    except Exception as ex:
        notes.append(f"부서 비중 범위 확인 실패 ({type(ex).__name__}) — 수동 확인")
    notes.append("실적 발표 기간·실적 악재 거부권·킬스위치 중 진입 여부는 자동으로 다시 검사하지 않음 — 감사 기록(gate_log.csv)으로 수동 확인")
    return bad, notes


def protected_changes(start: str, end: str) -> list[str]:
    """보호 파일을 봇이 바꾼 커밋 (사람·승인 PR 커밋은 위반 아님). git 기록이 없으면 빈 목록."""
    try:
        out = subprocess.run(["git", "log", f"--since={start}", f"--until={end} 23:59", "--format=%h|%an|%ad|%s",
                              "--date=short", "--", *PROTECTED], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return []
    return [f"보호 파일을 봇이 수정: {h} {a} {d} {s[:40]}" for h, a, d, s in
            (line.split("|", 3) for line in out.splitlines() if line.count("|") >= 3) if a in BOT_AUTHORS]


# ---------- 2-1. 성적 ----------
def perf(eq: pd.Series, spy: pd.Series | None, start: str, end: str, account: float) -> dict:
    """기간 성적. 기준값 = 기간 시작 전날 값 (없으면 시작 자산). MDD 는 기준값도 고점으로 친다 (보완 4)."""
    base = equity_before(eq, start, account)
    e = eq[(eq.index >= pd.Timestamp(start)) & (eq.index <= pd.Timestamp(end))]
    out = {"base": base, "days": len(e), "ret": None, "mdd": None, "spy_ret": None, "spy_mdd": None}
    if len(e):
        p = G.perf_stats(e.values, base)
        out.update(ret=p["total_ret_pct"], mdd=p["mdd_pct"], cagr=p["cagr_pct"])
    if spy is not None and len(spy):
        sb = spy[spy.index < pd.Timestamp(start)]
        sp = spy[(spy.index >= pd.Timestamp(start)) & (spy.index <= pd.Timestamp(end))]
        if len(sb) and len(sp):
            p = G.perf_stats(sp.values, float(sb.iloc[-1]))
            out.update(spy_ret=p["total_ret_pct"], spy_mdd=p["mdd_pct"], spy_cagr=p["cagr_pct"], spy_days=len(sp))
    return out


def trades(book: pd.DataFrame, start: str, end: str) -> dict:
    cl = book[(book["status"] == "closed") & book["exit_date"].notna() & book["entry_date"].notna()
              & (book["exit_date"].astype(str) >= start) & (book["exit_date"].astype(str) <= end)]
    st = G.trade_stats(cl)
    st["open"] = int((book["status"] == "open").sum())
    return st


def stop_ratio(mdd: float | None, spy_mdd: float | None) -> float | None:
    """3절: 섀도 MDD ÷ SPY MDD (SPY MDD 가 2%보다 작으면 2%로)."""
    if mdd is None or spy_mdd is None:
        return None
    return round(abs(mdd) / abs(min(spy_mdd, -2.0)), 2)


# ---------- 2-2. 거부권 효과 ----------
def veto_effect(log: pd.DataFrame, start: str, end: str) -> list[str]:
    if log.empty:
        return ["감사 기록 없음"]
    lg = log[(log["signal_date"].astype(str) >= start) & (log["signal_date"].astype(str) <= end)]
    v = lg[lg["fails"].astype(str).str.contains("거부권", na=False)]
    sc = pd.read_csv("ledger/scores.csv") if Path("ledger/scores.csv").exists() else pd.DataFrame()

    def ex5(rows):
        if sc.empty or rows.empty:
            return None, 0
        m = rows.merge(sc[["date", "ticker", "ex_5"]].drop_duplicates(["date", "ticker"]),
                       left_on=["signal_date", "ticker"], right_on=["date", "ticker"], how="left")
        x = pd.to_numeric(m["ex_5"], errors="coerce").dropna()
        return (round(float(x.mean()), 2) if len(x) else None), len(x)

    a, na = ex5(v)
    p, npass = ex5(lg[lg["signal_date"].isin(v["signal_date"]) & (lg["decision"] == "통과")])
    return [f"실적 악재 거부권으로 거절: {len(v)}건" + (f" ({', '.join(v['ticker'] + ' ' + v['signal_date'].astype(str).str[5:])})" if len(v) else ""),
            f"5일 초과수익 평균: 거부된 종목 {fmt(a)} ({na}건) vs 같은 날 통과 종목 {fmt(p)} ({npass}건) — 표본이 작아 결론 내지 않음",
            "AI 필터(chart-ai 판독 A/B 차이): 신호일 20일 기준이라 이 보고서에서 판정하지 않음 (기준 문서 2-2)"]


# ---------- 5. 성적 분해 (고정 절 ①~③ 자동 계산, 기록용·판정과 무관 — 2026-11-25) ----------
# 방법: reports/게이트_1차보류_후속분석_2026-11-23.md 2~4절 (11/25 재점검 보고서 고정 절 A~C 와 같은 식)
def _held(book: pd.DataFrame) -> pd.DataFrame:
    b = book[book["entry_date"].notna() & pd.to_numeric(book["entry"], errors="coerce").notna()].copy()
    b["amt"] = pd.to_numeric(b["entry"], errors="coerce") * pd.to_numeric(b["shares"], errors="coerce")
    b["pnl"] = pd.to_numeric(b["pnl_usd"], errors="coerce").fillna(0)
    b["ed"], b["xd"] = b["entry_date"].astype(str), b["exit_date"].where(b["exit_date"].notna(), "9999").astype(str)
    b.loc[b["status"] != "closed", "xd"] = "9999"
    return b


def cash_on(book: pd.DataFrame, day: str, account: float) -> float:
    """그날 종가 장부 현금 = 시작 금액 + 그날까지 청산 손익 − 그날 종가에 보유 중인 종목 매수 금액 (gate.equity_curve 와 같은 식)."""
    b = _held(book)
    done = b["xd"] <= day
    return account + float(b.loc[done, "pnl"].sum()) - float(b.loc[(b["ed"] <= day) & ~done, "amt"].sum())


def exposure(book: pd.DataFrame, eq: pd.Series, spy: pd.Series, start: str, end: str, account: float) -> list[dict]:
    """날짜별 투자 비중. 그날 노출 = (전날 종가 보유 평가액 + 그날 시가 진입 금액) ÷ 전날 평가액 (베타 1 가정)."""
    b, rows = _held(book), []
    prev_day = (eq[eq.index < pd.Timestamp(start)].index[-1].strftime("%Y-%m-%d")
                if (eq.index < pd.Timestamp(start)).any() else None)
    prev_eq = equity_before(eq, start, account)
    prev_inv = prev_eq - cash_on(book, prev_day, account) if prev_day else 0.0
    for d, e in eq[(eq.index >= pd.Timestamp(start)) & (eq.index <= pd.Timestamp(end))].items():
        ds = d.strftime("%Y-%m-%d")
        c = cash_on(book, ds, account)
        sp = spy[spy.index <= d]
        sr = float(sp.iloc[-1] / sp.iloc[-2] - 1) if len(sp) >= 2 and sp.index[-1] == d else None
        rows.append({"date": ds, "equity": float(e), "cash": c, "w_close": (float(e) - c) / float(e),
                     "w_day": (prev_inv + float(b.loc[b["ed"] == ds, "amt"].sum())) / prev_eq, "w_prev": prev_inv / prev_eq, "spy": sr})
        prev_eq, prev_inv = float(e), float(e) - c
    return rows


def selection(rows: list[dict], base: float, w: str = "w_day") -> dict:
    """선택 효과 = 섀도 수익률 − 노출 반영 SPY (비중 × SPY 일별 수익률을 이어 붙임). SPY 가 빠진 날이 있으면 None.
    w: "w_day" = 그날 노출(시가 진입 포함, 후속분석 4절·고정 절 ③) / "w_prev" = 전날 종가 비중(후속분석 3-4절·고정 절 ②)"""
    if not rows or any(r["spy"] is None for r in rows):
        return {"ret": None, "adj": None, "spy": None, "sel": None}
    adj = spy_c = 1.0
    for r in rows:
        adj *= 1 + r[w] * r["spy"]
        spy_c *= 1 + r["spy"]
    ret = (rows[-1]["equity"] / base - 1) * 100
    return {"ret": round(ret, 2), "adj": round((adj - 1) * 100, 2), "spy": round((spy_c - 1) * 100, 2),
            "sel": round(ret - (adj - 1) * 100, 2)}


def breakdown(book: pd.DataFrame, eq: pd.Series, spy: pd.Series | None, start: str, end: str, account: float,
              exclude: list[str] | None = None) -> list[str]:
    """고정 절 ①~③ 을 표로. 표본은 청산 거래 수와 진입 묶음 수(같은 날 진입 = 1) 둘 다, 묶음 30개 미만은 '증명 안 됨'."""
    exclude = exclude or []
    base = equity_before(eq, start, account)
    e = eq[(eq.index >= pd.Timestamp(start)) & (eq.index <= pd.Timestamp(end))]
    if not len(e):
        return ["- 기간 안 자산 기록 없음"]
    cl = book[(book["status"] == "closed") & book["exit_date"].notna()
              & (book["exit_date"].astype(str) >= start) & (book["exit_date"].astype(str) <= end)]
    proof = lambda n: "증명 안 됨 (묶음 30개 미만)" if n < 30 else "표본 충분"
    L = ["", "## 5. 성적 분해 (고정 절 자동 계산 — 기록용, 판정과 무관)", "",
         "### ① 오류 거래 제외 재계산"]
    x = cl[~cl["id"].astype(str).isin(exclude)]
    for name, t in (("전체", cl), (f"오류 거래 {len(cl) - len(x)}건 제외", x)):
        st = G.trade_stats(t)
        ret = (float(e.iloc[-1]) - float(pd.to_numeric(cl.loc[~cl.index.isin(t.index), "pnl_usd"], errors="coerce").sum()) - base) / base * 100
        L.append(f"- {name}: 청산 {st['n']}건 · 묶음 {t['entry_date'].nunique()}개 · 승률 {fmt(st['win_pct'], 1, '%').lstrip('+')} · "
                 f"평균 R {fmt(st['avg_r'], 2, '')} · PF {st['profit_factor'] if st['profit_factor'] is not None else '–'} · "
                 f"실현 ${pd.to_numeric(t['pnl_usd'], errors='coerce').sum():,.2f} · 기간 수익률 {fmt(round(ret, 2))} → {proof(t['entry_date'].nunique())}")
    if not exclude:
        L.append("- 오류 거래 지정 없음 (`--exclude=장부id,…` 로 지정)")
    if spy is None:
        return L + ["", "### ②·③ SPY 시세를 받지 못해 계산 못 함 (N/A)"]
    rows = exposure(book, eq, spy, start, end, account)
    # ② 가장 나쁜 주: 주간 수익률 = 그 주 마지막 자산 ÷ 전주 마지막 자산(첫 주는 기준값)
    wk = pd.Series([r["equity"] for r in rows], index=pd.to_datetime([r["date"] for r in rows]))
    last = wk.groupby(wk.index.to_period("W")).last()
    prevs = [base] + list(last.values[:-1])
    wret = pd.Series([(v / p - 1) * 100 for v, p in zip(last.values, prevs)], index=last.index)
    w = wret.idxmin()
    wr = [r for r in rows if pd.Period(r["date"], "W") == w]
    ws = selection(wr, prevs[list(last.index).index(w)], "w_prev")
    stops = cl[(cl["exit_reason"] == "손절") & cl["exit_date"].astype(str).isin([r["date"] for r in wr])]
    multi = stops.groupby(stops["exit_date"].astype(str)).agg(n=("ticker", "size"), pnl=("pnl_usd", "sum"))
    multi = multi[multi["n"] >= 2]
    sec = stops["sector"].value_counts()
    L += ["", f"### ② 가장 나쁜 주 — {wr[0]['date']} ~ {wr[-1]['date']} (주간 {fmt(round(wret[w], 2))})",
          f"- SPY {fmt(ws['spy'])} · 노출 반영 SPY {fmt(ws['adj'])} (전날 종가 비중 " + " · ".join(f"{r['w_prev']:.2f}" for r in wr)
          + f") · 선택 효과 {fmt(ws['sel'], 2, '%p')}",
          f"- 그 주 손절 {len(stops)}건 ${pd.to_numeric(stops['pnl_usd'], errors='coerce').sum():,.2f} · 가장 많은 섹터 "
          + (f"{sec.index[0]} {sec.iloc[0]}건" if len(sec) else "–"),
          "- 동시 손절(같은 날 2건 이상): " + (", ".join(f"{d[5:]} {int(r.n)}건 ${r.pnl:,.2f}" for d, r in multi.iterrows()) or "없음"),
          "- 종목별 주간 손익(보유 중 평가 변화 포함)은 지난 날짜 현재가가 장부에 남지 않아 자동 계산하지 않음 (손 계산은 커밋별 기록 사용)"]
    s = selection(rows, base)
    L += ["", "### ③ 투자 비중·노출 반영 SPY·선택 효과", "",
          "| 날짜 | 평가액 | 현금 | 비중(종가) | 그날 노출 | SPY 그날 |", "|---|---|---|---|---|---|"]
    L += [f"| {r['date'][5:]} | {r['equity']:,.0f} | {r['cash']:,.0f} | {r['w_close']:.2f} | {r['w_day']:.2f} | "
          f"{fmt(round(r['spy'] * 100, 2) if r['spy'] is not None else None)} |" for r in rows]
    L += [f"| 평균 | | | {sum(r['w_close'] for r in rows) / len(rows):.2f} | {sum(r['w_day'] for r in rows) / len(rows):.2f} | 누적 {fmt(s['spy'])} |", "",
          f"- 섀도 {fmt(s['ret'])} − 노출 반영 SPY {fmt(s['adj'])} = **선택 효과 {fmt(s['sel'], 2, '%p')}** → "
          f"{proof(cl['entry_date'].nunique())} (청산 {len(cl)}건 · 묶음 {cl['entry_date'].nunique()}개)",
          "- 한계: 보유 종목 베타를 1로 본 단순 분해. 현금이 음수인 날은 노출이 1배를 넘는다"]
    return L


# ---------- 보고서 ----------
def build(start: str, end: str, title: str, spy: pd.Series | None = None, runs=None, exclude: list[str] | None = None) -> str:
    rules = yaml.safe_load(G.RULES.read_text(encoding="utf-8"))
    acct = float(rules["account_usd"])
    book = G.load_book()
    eqd = pd.read_csv(G.EQUITY)
    eq = pd.Series(eqd["equity"].astype(float).values, index=pd.to_datetime(eqd["date"])).sort_index()
    log = G.read_csv(G.LOG)
    spy = W.spy_close() if spy is None else spy
    days = [d for d in (spy.index if spy is not None else pd.bdate_range(start, end))
            if pd.Timestamp(start) <= d <= pd.Timestamp(end)]

    ops, oneoff, unknown = runs if runs is not None else run_failures(start, end)
    gaps = missing_days(eq, days)
    cost, cap_hit, cost_notes = api_cost(start, end)
    viol, rule_notes = rule_violations(book, eq, rules, start, end)
    pf = perf(eq, spy, start, end, acct)
    tr = trades(book, start, end)
    ratio = stop_ratio(pf["mdd"], pf["spy_mdd"])

    # 항목 상태: True 충족 / False 미달 / None 자동 확인 못 함 (저장소 기록·비용 기록을 못 읽음)
    ok1 = False if (ops or gaps) else (None if unknown else True)
    chart_unread = any("못 읽음" in x for x in cost_notes)
    ok2 = False if (cost > COST_BUDGET or cap_hit) else (None if chart_unread else True)
    ok3 = not viol
    stop = ratio is not None and ratio > 2.5
    items = (("1-1 운영 오류", ok1), ("1-2 비용", ok2), ("1-3 규칙 위반", ok3))
    if stop:
        hint = "섀도 유지 (중지 조건 해당)"
    elif any(ok is False for _, ok in items):
        hint = "보류 (미달 항목: " + ", ".join(n for n, ok in items if ok is False) + ")"
    elif any(ok is None for _, ok in items):
        hint = "확인 필요 (자동 확인 못 한 항목: " + ", ".join(n for n, ok in items if ok is None) + ")"
    else:
        hint = "진행 (단, 아래 '수동 확인' 항목과 장부 원본 대조 결과를 확인한 뒤 확정)"
    yn = lambda ok: "✅ 충족" if ok is True else ("❌ 미달" if ok is False else "⚠️ 확인 필요")

    L = [f"# 게이트 {title} 보고서 (초안) — 기간 {start} ~ {end}", "",
         f"**결론(초안): {hint}**", "",
         "> 이 문서는 `scripts/gate_report.py` 가 만든 초안이다. 판정 기준은 `docs/게이트_2주점검_기준.md` + 보완 1~5 그대로이며,",
         "> 도구가 자동 확인하지 못한 항목('수동 확인')과 장부 원본 대조 결과(`docs/재점검_확인기록.md`)를 확인한 뒤 결론을 확정한다.", "",
         "## 1. 진행 조건", "",
         f"### 1-1. 운영 오류 0건 — {yn(ok1)}",
         f"- 정기 작업 실패: {len(ops)}건" + ("".join(f"\n  - {x}" for x in ops)),
         f"- 자산 기록 없는 미국 거래일: {', '.join(gaps) if gaps else '없음'}",
         "- 장부 숫자 원본 대조(0.1%p): 이 도구는 계산하지 않음 — `진단: 장부 원본 시세 대조` 결과로 수동 확인",
         "- `continue-on-error` 단계 실패: 2026-11-06부터 실행 전체 실패로 기록되므로 위 '정기 작업 실패'에 포함됨 (보완 1)"]
    if unknown:
        L.append(f"- ⚠️ 실행 기록 확인 못 한 저장소 (토큰 없음): {', '.join(unknown)} — 수동 확인 전까지 충족으로 보지 않음 (항목 상태 '확인 필요')")
    if oneoff:
        L.append(f"- 참고(오류 아님) 일회성 백테스트·진단 실패 {len(oneoff)}건" + "".join(f"\n  - {x}" for x in oneoff))
    L += ["", f"### 1-2. 비용 예산 안 — {yn(ok2)}",
          f"- 정기 운영 API 비용 합계: ${cost:.2f} (예산 ${COST_BUDGET:.0f} 이하)",
          f"- 하루 호출 상한 도달일: {', '.join(cap_hit) if cap_hit else '없음'}"]
    L += [f"- {x}" for x in cost_notes]
    L += ["", f"### 1-3. 규칙 위반 0건 — {yn(ok3)}",
          f"- 위반: {len(viol)}건" + "".join(f"\n  - {x}" for x in viol)]
    L += [f"- {x}" for x in rule_notes]
    L += ["- 갭 하락으로 실제 손실이 계획 위험보다 커진 것은 위반이 아님 (기록만)", "",
          "## 2. 기록만 (판정에 쓰지 않음)", "",
          "### 2-1. 섀도 수익률·MDD vs SPY",
          f"- 기준: 섀도 = 기간 시작 전날 장부 자산 ${pf['base']:,.2f}, SPY = 시작 전날 종가. MDD는 기준값도 고점으로 침",
          "", "| | 총 수익률 | CAGR(참고·기간 짧음) | MDD |", "|---|---|---|---|",
          f"| 섀도 ({pf['days']}거래일) | {fmt(pf['ret'])} | {fmt(pf.get('cagr'), 1)} | {fmt(pf['mdd'])} |",
          f"| SPY | {fmt(pf['spy_ret'])} | {fmt(pf.get('spy_cagr'), 1)} | {fmt(pf['spy_mdd'])} |", "",
          f"- 기간 중 청산 거래 {tr['n']}건 · 승률 {fmt(tr['win_pct'], 1, '%').lstrip('+')} · 평균 R {fmt(tr['avg_r'], 2, '')} · "
          f"PF {tr['profit_factor'] if tr['profit_factor'] is not None else '–'} · 현재 보유 {tr['open']}종목",
          "- 비용: 11-10 체결분부터 매수·매도 각 0.10% 포함 (보완 4)", "",
          "### 2-2. AI 필터·거부권 효과"]
    L += [f"- {x}" for x in veto_effect(log, start, end)]
    L += ["", "## 3. 페이퍼 중지 조건",
          f"- 섀도 MDD {fmt(pf['mdd'])} ÷ SPY MDD {fmt(pf['spy_mdd'])} (2%보다 작으면 2%) = "
          f"**{ratio if ratio is not None else '–'}배** (중지선 2.5배) → {'🚨 해당' if stop else '해당 없음' if ratio is not None else '계산 못 함'}",
          "", "## 4. 결과별 처리 (기준 문서 4절)",
          "- 진행: 페이퍼 주문 코드 변경 요약을 사용자에게 보여주고 승인 후 작업",
          "- 보류: 원인 고치고 같은 기준으로 다시 점검",
          "- 섀도 유지: 다음 과제(낙폭 축소 연구)를 먼저"]
    L += breakdown(book, eq, spy, start, end, acct, exclude)
    L += ["",
          "## 근거 파일",
          "- `ledger/shadow_equity.csv`, `ledger/shadow_book.csv`, `ledger/gate_log.csv`, `ledger/api_usage.csv`, `ledger/scores.csv`",
          "- `firm/gate_rules.yaml`, `firm/limits.yaml`, `firm/tunable.yaml`, GitHub Actions 실행 기록"]
    return "\n".join(L) + "\n"


def main() -> int:
    kw = dict(a.lstrip("-").split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a)
    start, end = kw.get("start"), kw.get("end")
    if not start or not end:
        print(__doc__)
        return 1
    text = build(start, end, kw.get("title", "점검"), exclude=[x for x in kw.get("exclude", "").split(",") if x])
    if kw.get("out"):
        Path(kw["out"]).write_text(text, encoding="utf-8")
        print(f"초안 저장: {kw['out']}")
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
