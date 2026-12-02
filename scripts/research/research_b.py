"""연구 B + 손절 연구 그림자 장부 비교 (읽기 전용, AI 호출 없음, 비용 $0).

사전 등록 (결과 전 고정, 바꾸지 않음):
  research/prereg/R-013-1.md  국면 필터 (SPY 20·50일선 아래 또는 VIX 급등 → 신규 1R 50%)
  research/prereg/R-013-2.md  포트폴리오 베타 상한 1.2
  research/prereg/R-014-1.md  손절 규칙 S1 (2.5×ATR) · S2 (종가 손절)
비교 대상: 현행 그림자 장부 규칙을 같은 신호·같은 진입 시가·같은 비용(편도 0.1%, 11-10 이전도 적용)으로 다시 돌린 것 ('현행').
엔진: scripts/research/engine.py (게이트와 같은 체결 계산)를 그대로 쓴다. 게이트·장부는 읽기만 한다.

사용법: python scripts/research/research_b.py [--save]   (야후 일봉 필요 — GitHub 실행에서)
쓰는 곳(--save): data/research/research_b.json, docs/research/연구B_결과.md
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import sys
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine as E  # noqa: E402
import gate as G  # noqa: E402

VIX = "^VIX"
FOLLOW = {"follow_log": True}
OFFICIAL = {"R-013-1": "2026-11-24", "R-013-2": "2026-11-24", "S1": "2026-11-25", "S2": "2026-11-25"}
LABEL = {"현행": "현행 규칙 다시 돌림 (비교 대상)", "R-013-1": "국면 필터 (1R 50%)", "R-013-2": "베타 상한 1.2",
         "S1": "손절 2.5×ATR", "S2": "종가 손절"}
MIN_CHANGED = 30
BETA_CAP, BETA_DAYS, BETA_MIN = 1.2, 60, 40
OUT_JSON = Path("data/research/research_b.json")
OUT_MD = Path("docs/research/연구B_결과.md")


# ───────────── 규칙 조건 (신호일 s 장 마감 자료만) ─────────────
def regime_cut(px: dict, s: str) -> bool | None:
    """R-013-1 축소 조건. 자료가 없으면 None (N/A)."""
    spy, vix = px.get(G.BENCH), px.get(VIX)
    d = pd.Timestamp(s)
    if spy is None or vix is None or d not in spy.index or d not in vix.index:
        return None
    c = spy["Close"][spy.index <= d]
    v = vix["Close"][vix.index <= d]
    if len(c) < 50 or len(v) < 6:
        return None
    a = c.iloc[-1] < c.iloc[-20:].mean() and c.iloc[-1] < c.iloc[-50:].mean()
    b = v.iloc[-1] >= v.iloc[-6] * 1.20 or v.iloc[-1] >= 30
    return bool(a or b)


def beta_of(px: dict, ticker: str, s: str) -> float:
    """R-013-2: 60거래일 일간 수익률을 SPY 에 회귀한 기울기. 40일 미만이면 1.0."""
    df, spy = px.get(ticker), px.get(G.BENCH)
    if df is None or spy is None:
        return 1.0
    d = pd.Timestamp(s)
    j = pd.concat([df["Close"][df.index <= d], spy["Close"][spy.index <= d]], axis=1, join="inner").pct_change().dropna()
    j = j.iloc[-BETA_DAYS:]
    if len(j) < BETA_MIN:
        return 1.0
    x, y = j.iloc[:, 1].to_numpy(), j.iloc[:, 0].to_numpy()
    vx = x.var(ddof=1)
    return float(np.cov(y, x, ddof=1)[0, 1] / vx) if vx > 0 else 1.0


def port_beta(b: dict, px: dict, s: str, equity: float, extra: list[dict]) -> float:
    """Σ(보유 평가액 비중 × 베타), 현금 베타 0. extra = 오늘 이미 넣은 진입 대기."""
    tot = 0.0
    for t in [x for x in b["trades"] if x["status"] in ("open", "pending")] + extra:
        if t["status"] == "open":
            val = (t["last_close"] or t["entry"]) * t["shares"]
        else:
            val = (t["plan_px"] or 0) * (t["plan_shares"] or 0)
        tot += val / equity * beta_of(px, t["ticker"], s)
    return tot


# ───────────── S2 종가 손절 ─────────────
def step_open_close_stop(t: dict, day: pd.Timestamp, bar, rules: dict, holding: int) -> None:
    """현행 step_open 과 같되, 손절은 종가 ≤ 손절가일 때 종가로. 익절은 장중 (닿으면 익절 먼저)."""
    ds = day.strftime("%Y-%m-%d")
    op, hi, lo, cl = (float(bar[c]) for c in ("Open", "High", "Low", "Close"))
    k = t["k"]
    raw = reason = None
    if hi >= t["target"]:
        raw, reason = (max(t["target"], op) if k > 0 else t["target"]), "익절"
    elif cl <= t["stop"]:
        raw, reason = cl, "손절(종가)"
    elif k + 1 >= holding:
        raw, reason = cl, "보유기간 만료"
    if t["mae_px"] is None or lo < t["mae_px"]:
        t["mae_px"], t["mae_date"] = round(lo, 4), ds
    if t["mfe_px"] is None or hi > t["mfe_px"]:
        t["mfe_px"], t["mfe_date"] = round(hi, 4), ds
    t.update(k=k + 1, last_close=cl, last_date=ds)
    if raw is not None:
        ex = round(raw * (1 - G.slip_on(rules, day)), 4)
        pnl = round((ex - t["entry"]) * t["shares"], 2)
        t.update(status="closed", exit_date=ds, exit=ex, reason=reason, pnl=pnl,
                 r=round(pnl / t["risk_usd"], 2) if t["risk_usd"] else None)


_ENTER = E.enter


def enter_half(t: dict, day, df, rules, eq_base, maxpos, cash_avail=None, cash_mode=None) -> float:
    """R-013-1: 현행 진입 계산 뒤 축소 대상이면 수량 절반 (소수점 버림). 1주 미만이면 진입 취소."""
    spent = _ENTER(t, day, df, rules, eq_base, maxpos, cash_avail, cash_mode)
    if not t.get("half") or t["status"] != "open":
        return spent
    sh = math.floor(t["shares"] / 2)
    if sh < 1:
        t.update(status="cancelled", reason="수량 0 (국면 필터 절반)", entry_date=None, entry=None, shares=0)
        return 0.0
    t.update(shares=sh, risk_usd=round(sh * t["per"], 2))
    return sh * t["entry"]


@contextmanager
def patched(step_fn, enter_fn):
    old = E.step_open, E.enter
    E.step_open, E.enter = step_fn, enter_fn
    try:
        yield
    finally:
        E.step_open, E.enter = old


# ───────────── 장부 돌리기 ─────────────
def run_book(variant: str, log: pd.DataFrame, px: dict, rules: dict, holding: int) -> dict:
    r = copy.deepcopy(rules)
    r.setdefault("costs", {})["start_date"] = "2000-01-01"     # 11-10 이전에도 같은 비용 (4-3절)
    if variant == "S1":
        r["risk"]["stop_atr"] = 2.5
    b, days, na, changed, judged = E.new_book(), [], set(), set(), set()
    log = log.copy()
    log["signal_date"] = log["signal_date"].astype(str)
    idx = px[G.BENCH].index
    todo = [d for d in idx if d >= pd.Timestamp(log["signal_date"].min())]
    step = step_open_close_stop if variant == "S2" else E.step_open
    ent = enter_half if variant == "R-013-1" else _ENTER
    for day in todo:
        ds = day.strftime("%Y-%m-%d")
        with patched(step, ent):
            row = E.step_book(b, FOLLOW, day, px, r, holding)
        if row.get("equity") is not None:
            days.append(row)
        new = [x for _, x in log.iterrows() if x["signal_date"] <= ds and f"{x['signal_date']}|{x['ticker']}" not in judged]
        if not new:
            continue
        before = len(b["trades"])
        E.judge_signals(b, variant, FOLLOW, new, r)
        for x in new:
            judged.add(f"{x['signal_date']}|{x['ticker']}")
        added = b["trades"][before:]
        equity = b["equity"][-1][1] if b["equity"] else float(r["account_usd"])
        if variant == "R-013-1":
            for t in added:
                cut = regime_cut(px, t["signal"])
                if cut is None:
                    na.add(t["signal"])
                elif cut:
                    t["half"] = True      # 진입 때 수량 절반 (소수점 버림) — enter_half
                    changed.add(t["signal"])
        elif variant == "R-013-2":
            keep = []
            for t in added:
                if port_beta(b, px, t["signal"], equity, keep + [t]) > BETA_CAP:
                    t.update(status="cancelled", reason=f"베타 상한 {BETA_CAP} 초과 (연구)")
                    changed.add(t["signal"])
                else:
                    keep.append(t)
    return {"variant": variant, "book": b, "days": days, "na": sorted(na), "changed": sorted(changed)}


def _entered(b: dict) -> list[dict]:
    return [t for t in b["trades"] if t["entry_date"]]


def diff_bundles(base: dict, other: dict) -> set[str]:
    """S1·S2: 그 신호일 진입 중 청산일·청산가·수량이 현행과 하나라도 다른 신호일."""
    a = {t["id"]: (t["exit_date"], t["exit"], t["shares"], t["status"]) for t in base["book"]["trades"]}
    out = set()
    for t in other["book"]["trades"]:
        if a.get(t["id"]) != (t["exit_date"], t["exit"], t["shares"], t["status"]):
            out.add(t["signal"])
    return out


def metrics(res: dict, px: dict, since: str | None, account: float, excl: set[str]) -> dict:
    """since 이후 신호일 거래만 (None = 전체). 자산 곡선 지표는 since 첫날부터 다시 잰다."""
    tr = [t for t in _entered(res["book"]) if (since is None or t["signal"] >= since) and t["signal"] not in excl]
    pnl = sum(E.pnl_of(t) for t in tr)
    risk = sum(float(t["risk_usd"] or 0) for t in tr)
    eq = [(d["date"], d["equity"], d.get("invested", 0.0)) for d in res["days"]]
    if since:
        eq = [e for e in eq if e[0] >= since]
    base_eq = account
    if since and res["days"]:
        prev = [d for d in res["days"] if d["date"] < since]
        base_eq = prev[-1]["equity"] if prev else account
    st = G.perf_stats([e[1] for e in eq], base_eq) if eq else {"total_ret_pct": None, "mdd_pct": None}
    sel = None
    spy = px.get(G.BENCH)
    if eq and spy is not None:   # 노출 반영 SPY: 하루 SPY 수익 × 전날 투자 비중
        c = spy["Close"]
        prev_eq, prev_inv, spy_part = base_eq, 0.0, 0.0
        for ds, e, inv in eq:
            d = pd.Timestamp(ds)
            if d in c.index:
                i = c.index.get_loc(d)
                if i > 0:
                    spy_part += (prev_inv / prev_eq) * (c.iloc[i] / c.iloc[i - 1] - 1) * 100
            prev_eq, prev_inv = e, inv
        sel = round((st["total_ret_pct"] or 0) - spy_part, 2)
    return {"trades": len(tr), "bundles": len({t["entry_date"] for t in tr}),
            "avg_R": round(pnl / risk, 3) if risk else None, "ret_pct": st["total_ret_pct"], "mdd_pct": st["mdd_pct"],
            "selection_pp": sel, "loss_over_1R": sum(1 for t in tr if t["status"] == "closed" and (t["r"] or 0) < -1.05)}


def verdict(name: str, m: dict, base: dict, n_changed: int) -> str:
    if n_changed < MIN_CHANGED:
        return f"증명 안 됨 (바뀐 묶음 {n_changed}/{MIN_CHANGED})"
    if m["mdd_pct"] is None or base["mdd_pct"] is None:
        return "N/A"
    mdd_gain = m["mdd_pct"] - base["mdd_pct"]            # MDD 는 음수: 덜 음수면 개선
    ret_loss = (base["ret_pct"] or 0) - (m["ret_pct"] or 0)
    if mdd_gain >= 1.0 and ret_loss <= mdd_gain / 2:
        return "개선 후보"
    if name in ("S1", "S2") and ret_loss < 0 and mdd_gain >= 0:
        return "개선 후보"
    return "개선 아님"


def compare(log: pd.DataFrame, px: dict, rules: dict, holding: int) -> dict:
    account = float(rules["account_usd"])
    res = {v: run_book(v, log, px, rules, holding) for v in ("현행", "R-013-1", "R-013-2", "S1", "S2")}
    out = {}
    for v in ("R-013-1", "R-013-2", "S1", "S2"):
        ch = set(res[v]["changed"]) if v.startswith("R-") else diff_bundles(res["현행"], res[v])
        excl = set(res[v]["na"])
        since = OFFICIAL[v]
        off, ref = metrics(res[v], px, since, account, excl), metrics(res[v], px, None, account, excl)
        b_off, b_ref = metrics(res["현행"], px, since, account, excl), metrics(res["현행"], px, None, account, excl)
        n_ch = len({s for s in ch if s >= since and s not in excl})
        out[v] = {"label": LABEL[v], "official_from": since, "official": off, "base_official": b_off,
                  "reference": ref, "base_reference": b_ref, "changed_official": n_ch,
                  "changed_all": len(ch - excl), "na_dates": sorted(excl), "verdict": verdict(v, off, b_off, n_ch)}
    return out


def render(out: dict, asof: str) -> str:
    def f(x, fmt="+.2f"):
        return "–" if x is None or (isinstance(x, float) and math.isnan(x)) else format(x, fmt)
    L = [f"# 연구 B·손절 연구 그림자 장부 비교 (자동 생성 {asof}, 기록용)", "",
         "> 사전 등록: research/prereg/R-013-1·R-013-2·R-014-1 (결과 전 고정). 판정 권한 없음. 실전 반영은 별도 4단계.",
         "> '공식' = 사전 등록 뒤 신호일만. '참고' = 2026-11-05 부터 전체 (계기가 된 기간이라 낙관 편향 있음).", "",
         "| 연구 | 판정 (공식) | 바뀐 묶음 공식/전체 | 구분 | 거래·묶음 | 평균 R | 수익률 % | MDD % | 선택 효과 %p | 1R 초과 손실 |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for v, o in out.items():
        for tag, m in (("공식 — 규칙", o["official"]), ("공식 — 현행", o["base_official"]),
                       ("참고 — 규칙", o["reference"]), ("참고 — 현행", o["base_reference"])):
            first = tag == "공식 — 규칙"
            L.append(f"| {v + ' ' + o['label'] if first else ''} | {('**' + o['verdict'] + '**') if first else ''} | "
                     f"{(str(o['changed_official']) + '/' + str(o['changed_all'])) if first else ''} | {tag} | "
                     f"{m['trades']}·{m['bundles']} | {f(m['avg_R'], '+.3f')} | {f(m['ret_pct'])} | {f(m['mdd_pct'])} | "
                     f"{f(m['selection_pp'])} | {m['loss_over_1R']} |")
    na = sorted({d for o in out.values() for d in o["na_dates"]})
    L += ["", f"- 자료 없음(N/A)으로 뺀 신호일: {', '.join(na) or '없음'}",
          "- 판정 문구: 바뀐 묶음 30개 미만이면 '증명 안 됨' — 숫자만 적고 결론·실전 반영 제안 없음.", ""]
    return "\n".join(L)


def vix_frames(px, tickers):
    """게이트 _frames 와 같되 거래량 칸이 없거나 0인 지수(^VIX)도 살린다."""
    out = {}
    for t in tickers:
        try:
            df = pd.DataFrame({k: px[k][t] for k in ["Open", "High", "Low", "Close"]}).dropna()
        except KeyError:
            continue
        if not df.empty:
            out[t] = df
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args(argv)
    import run as RUN   # scripts/research/run.py 의 fetch (같은 시세 받기 방식)
    rules = yaml.safe_load(G.RULES.read_text(encoding="utf-8"))
    holding = int(yaml.safe_load(G.TUNABLE.read_text(encoding="utf-8"))["holding_days"])
    log = G.read_csv(G.LOG)
    px, info = RUN.fetch(sorted(set(log["ticker"])) + [VIX], frames=vix_frames)
    px, _ = G.drop_unsettled(px)
    print(f"시세: {info['px_start']} ~ {info['px_end_exclusive']}, 못 받음: {', '.join(info['lost']) or '없음'}")
    out = compare(log, px, rules, holding)
    asof = px[G.BENCH].index[-1].strftime("%Y-%m-%d")
    md = render(out, asof)
    print(md)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(md + "\n")
    if a.save:
        OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
        OUT_JSON.write_text(json.dumps({"asof": asof, "results": out}, ensure_ascii=False, indent=1), encoding="utf-8")
        OUT_MD.write_text(md, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
