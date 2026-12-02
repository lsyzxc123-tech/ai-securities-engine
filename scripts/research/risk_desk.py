"""리스크 데스크 한도 4종 그림자 장부 비교 (C, 사전 등록 research/prereg/R-018-1.md · 한도 docs/risk-limits.md — 승인 전 섀도 전용).

읽기 전용, AI 호출 없음, 비용 $0. 게이트·장부는 읽기만 한다. 엔진·체결 계산은 scripts/research/engine.py, 장부 돌리는 틀은 research_b.py 와 같다.
  RD-1 섹터 매수 금액 ≤ 계좌 30% · RD-2 상관 > 0.7 묶음 최대 2종목 · RD-3 낙폭 −6% 중지/−3% 재개 · RD-4 변동성 타깃 10% (0.5~1.0배)
  RD-ALL 네 가지 모두

사용법: python scripts/research/risk_desk.py [--save]   (야후 일봉 필요 — GitHub 실행에서)
쓰는 곳(--save): data/research/risk_desk.json, docs/research/리스크데스크_결과.md
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine as E  # noqa: E402
import gate as G  # noqa: E402
import research_b as B  # noqa: E402

# ── docs/risk-limits.md 1절 (제안 값, 고정) ──
SECTOR_CAP_PCT = 30.0
CORR_MAX, CORR_DAYS, CORR_MIN_DAYS, CLUSTER_MAX = 0.7, 60, 40, 2
DD_HALT_PCT, DD_RESUME_PCT = -6.0, -3.0
VOL_TARGET, VOL_DAYS, VOL_MIN_DAYS, VOL_FLOOR, VOL_CAP = 10.0, 20, 10, 0.5, 1.0
OFFICIAL_FROM = "2026-11-26"
RULES_ALL = ("RD-1", "RD-2", "RD-3", "RD-4")
LABEL = {"RD-1": f"섹터 비중 ≤ {SECTOR_CAP_PCT:.0f}%", "RD-2": f"상관 > {CORR_MAX} 묶음 최대 {CLUSTER_MAX}종목",
         "RD-3": f"낙폭 {DD_HALT_PCT:.0f}% 중지 / {DD_RESUME_PCT:.0f}% 재개", "RD-4": f"변동성 타깃 {VOL_TARGET:.0f}% (×{VOL_FLOOR}~{VOL_CAP})",
         "RD-ALL": "네 가지 모두"}
OUT_JSON = Path("data/research/risk_desk.json")
OUT_MD = Path("docs/research/리스크데스크_결과.md")


# ───────────── 한도 계산 (신호일 장 마감 자료만) ─────────────
def corr_of(px: dict, a: str, b: str, s: str) -> float | None:
    da, db = px.get(a), px.get(b)
    if da is None or db is None:
        return None
    d = pd.Timestamp(s)
    j = pd.concat([da["Close"][da.index <= d], db["Close"][db.index <= d]], axis=1, join="inner").pct_change().dropna()
    j = j.iloc[-CORR_DAYS:]
    if len(j) < CORR_MIN_DAYS:
        return None
    c = j.iloc[:, 0].corr(j.iloc[:, 1])
    return None if pd.isna(c) else float(c)


def value_of(t: dict) -> float:
    if t["status"] == "open":
        return (t["last_close"] or t["entry"]) * t["shares"]
    return (t["plan_px"] or 0) * (t["plan_shares"] or 0)


def sector_ok(live: list[dict], t: dict, equity: float) -> tuple[bool, float]:
    if not isinstance(t.get("sector"), str) or not t["sector"]:
        return True, 0.0
    tot = sum(value_of(x) for x in live if x.get("sector") == t["sector"]) + value_of(t)
    pct = tot / equity * 100 if equity else 0.0
    return pct <= SECTOR_CAP_PCT, pct


def cluster_ok(px: dict, live: list[dict], t: dict) -> tuple[bool, list[str]]:
    hi = []
    for x in live:
        if x["ticker"] == t["ticker"]:
            continue
        c = corr_of(px, t["ticker"], x["ticker"], t["signal"])
        if c is not None and c > CORR_MAX:
            hi.append(x["ticker"])
    return len(hi) + 1 <= CLUSTER_MAX, hi


def dd_state(equity: list, halted: bool) -> tuple[bool, float]:
    """고점 대비 낙폭(%)과 중지 상태 (히스테리시스: −6% 이하 중지, −3% 위로 회복해야 재개)."""
    if not equity:
        return False, 0.0
    v = [e for _, e in equity]
    dd = (v[-1] / max(v) - 1) * 100
    if halted:
        return dd <= DD_RESUME_PCT, dd
    return dd <= DD_HALT_PCT, dd


def vol_scale(equity: list) -> float:
    v = pd.Series([e for _, e in equity][-(VOL_DAYS + 1):], dtype=float)
    r = v.pct_change().dropna()
    if len(r) < VOL_MIN_DAYS:
        return 1.0
    ann = float(r.std(ddof=1) * math.sqrt(252) * 100)
    if ann <= 0:
        return VOL_CAP
    return float(np.clip(VOL_TARGET / ann, VOL_FLOOR, VOL_CAP))


_ENTER = E.enter


def enter_scaled(t: dict, day, df, rules, eq_base, maxpos, cash_avail=None, cash_mode=None) -> float:
    """현행 진입 계산 뒤 RD-4 배율만큼 수량 축소 (소수점 버림). 1주 미만이면 진입 취소."""
    spent = _ENTER(t, day, df, rules, eq_base, maxpos, cash_avail, cash_mode)
    sc = t.get("vscale")
    if sc is None or sc >= 1.0 or t["status"] != "open":
        return spent
    sh = math.floor(t["shares"] * sc)
    if sh < 1:
        t.update(status="cancelled", reason="수량 0 (변동성 타깃)", entry_date=None, entry=None, shares=0)
        return 0.0
    t.update(shares=sh, risk_usd=round(sh * t["per"], 2))
    return sh * t["entry"]


def apply_desk(b: dict, added: list[dict], px: dict, rules_on: tuple, equity: float, state: dict) -> set[str]:
    """오늘 들어온 진입 대기에 한도 적용. 반환: 바뀐 신호일."""
    changed = set()
    if "RD-3" in rules_on:
        state["halted"], state["dd"] = dd_state(b["equity"], state.get("halted", False))
    vs = vol_scale(b["equity"]) if "RD-4" in rules_on else 1.0
    keep = []
    for t in added:
        live = [x for x in b["trades"] if x["status"] in ("open", "pending") and x not in added] + keep
        why = None
        if "RD-3" in rules_on and state.get("halted"):
            why = f"낙폭 서킷브레이커 ({state['dd']:.1f}%)"
        if not why and "RD-1" in rules_on:
            ok, pct = sector_ok(live, t, equity)
            why = None if ok else f"섹터 비중 {pct:.0f}% > {SECTOR_CAP_PCT:.0f}%"
        if not why and "RD-2" in rules_on:
            ok, hi = cluster_ok(px, live, t)
            why = None if ok else f"상관 > {CORR_MAX} 묶음 ({', '.join(hi)})"
        if why:
            t.update(status="cancelled", reason=f"리스크 데스크: {why} (연구)")
            changed.add(t["signal"])
            continue
        if vs < 1.0:
            t["vscale"] = vs
            changed.add(t["signal"])
        keep.append(t)
    return changed


def run_book(variant: str, log: pd.DataFrame, px: dict, rules: dict, holding: int) -> dict:
    r = copy.deepcopy(rules)
    r.setdefault("costs", {})["start_date"] = "2000-01-01"     # 11-10 이전에도 같은 비용 (R-013 과 같은 틀)
    on = RULES_ALL if variant == "RD-ALL" else ((variant,) if variant in RULES_ALL else ())
    b, days, changed, judged, state = E.new_book(), [], set(), set(), {}
    log = log.copy()
    log["signal_date"] = log["signal_date"].astype(str)
    todo = [d for d in px[G.BENCH].index if d >= pd.Timestamp(log["signal_date"].min())]
    for day in todo:
        ds = day.strftime("%Y-%m-%d")
        with B.patched(E.step_open, enter_scaled):
            row = E.step_book(b, B.FOLLOW, day, px, r, holding)
        if row.get("equity") is not None:
            days.append(row)
        new = [x for _, x in log.iterrows() if x["signal_date"] <= ds and f"{x['signal_date']}|{x['ticker']}" not in judged]
        if not new:
            continue
        before = len(b["trades"])
        E.judge_signals(b, variant, B.FOLLOW, new, r)
        for x in new:
            judged.add(f"{x['signal_date']}|{x['ticker']}")
        if on:
            equity = b["equity"][-1][1] if b["equity"] else float(r["account_usd"])
            changed |= apply_desk(b, b["trades"][before:], px, on, equity, state)
    return {"variant": variant, "book": b, "days": days, "na": [], "changed": sorted(changed)}


def spy_mdd(px: dict, since: str | None) -> float | None:
    spy = px.get(G.BENCH)
    if spy is None:
        return None
    c = spy["Close"][spy.index >= pd.Timestamp(since)] if since else spy["Close"]
    return round(float((c / c.cummax() - 1).min() * 100), 2) if len(c) else None


def compare(log: pd.DataFrame, px: dict, rules: dict, holding: int) -> dict:
    account = float(rules["account_usd"])
    res = {v: run_book(v, log, px, rules, holding) for v in ("현행",) + RULES_ALL + ("RD-ALL",)}
    s_off, s_ref = spy_mdd(px, OFFICIAL_FROM), spy_mdd(px, str(log["signal_date"].astype(str).min()))
    out = {}
    for v in RULES_ALL + ("RD-ALL",):
        ch = set(res[v]["changed"]) | B.diff_bundles(res["현행"], res[v])
        off, ref = B.metrics(res[v], px, OFFICIAL_FROM, account, set()), B.metrics(res[v], px, None, account, set())
        b_off, b_ref = B.metrics(res["현행"], px, OFFICIAL_FROM, account, set()), B.metrics(res["현행"], px, None, account, set())
        n_ch = len({s for s in ch if s >= OFFICIAL_FROM})
        vd = B.verdict(v, off, b_off, n_ch)
        if n_ch >= B.MIN_CHANGED and vd == "개선 아님" and (off["ret_pct"] or 0) > (b_off["ret_pct"] or 0) \
                and (off["mdd_pct"] or -1e9) >= (b_off["mdd_pct"] or -1e9):
            vd = "개선 후보"       # R-018-1 2절 셋째 줄 (수익률 ↑·MDD 안 나빠짐) — research_b 는 S1·S2 에만 적용하므로 여기서 보탬
        warn = None
        floor = min(s_off or -2.0, -2.0)
        if off["mdd_pct"] is not None and abs(off["mdd_pct"]) > abs(floor) * 2.5:
            warn, vd = f"MDD {off['mdd_pct']:.2f}% > SPY×2.5", "개선 아님"
        reasons = {}
        for t in res[v]["book"]["trades"]:
            if str(t.get("reason", "")).startswith("리스크 데스크"):
                k = t["reason"].split(":")[1].split("(")[0].strip().split(" ")[0]
                reasons[k] = reasons.get(k, 0) + 1
        out[v] = {"label": LABEL[v], "official_from": OFFICIAL_FROM, "official": off, "base_official": b_off,
                  "reference": ref, "base_reference": b_ref, "changed_official": n_ch, "changed_all": len(ch),
                  "na_dates": [], "verdict": vd, "warn": warn, "cancel_reasons": reasons,
                  "spy_mdd_official": s_off, "spy_mdd_reference": s_ref}
    return out


def render(out: dict, asof: str) -> str:
    md = B.render(out, asof)
    md = md.replace("# 연구 B·손절 연구 그림자 장부 비교", "# 리스크 데스크 한도 그림자 장부 비교 (C)")
    md = md.replace("> 사전 등록: research/prereg/R-013-1·R-013-2·R-014-1 (결과 전 고정). 판정 권한 없음. 실전 반영은 별도 4단계.",
                    "> 사전 등록: research/prereg/R-018-1.md · 한도 docs/risk-limits.md (**제안, 승인 전 섀도 전용**). 판정 권한 없음. 실전 반영은 별도 4단계.")
    extra = ["## 취소·축소 사유 (전체 기간)", ""]
    for v, o in out.items():
        rs = ", ".join(f"{k} {n}건" for k, n in sorted(o["cancel_reasons"].items())) or "없음"
        extra.append(f"- {v} {o['label']}: {rs}" + (f" · ⚠️ {o['warn']}" if o.get("warn") else ""))
    some = next(iter(out.values()), {})
    extra += ["", f"- SPY MDD: 공식 {some.get('spy_mdd_official')}% · 참고 {some.get('spy_mdd_reference')}% (하드 제약: 규칙 MDD ≤ SPY MDD × 2.5, SPY 2% 미만이면 2%)", ""]
    return md + "\n" + "\n".join(extra)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args(argv)
    import run as RUN   # scripts/research/run.py 의 fetch (같은 시세 받기 방식)
    rules = yaml.safe_load(G.RULES.read_text(encoding="utf-8"))
    holding = int(yaml.safe_load(G.TUNABLE.read_text(encoding="utf-8"))["holding_days"])
    log = G.read_csv(G.LOG)
    px, info = RUN.fetch(sorted(set(log["ticker"])))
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
