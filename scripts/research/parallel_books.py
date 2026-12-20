"""기록용 병렬 장부 (사전 등록 research/prereg/R-023-1.md — 결과 전 고정). 읽기 전용, AI 호출 없음, 비용 $0.

같은 게이트 로그·같은 진입 시가·같은 비용으로 장부를 나란히 다시 돌려 세 가지를 따로 본다.
  기준    : 현행 규칙 다시 돌림 (research_b.py 의 '현행' 과 같은 계산)
  NS      : 손절가로는 청산하지 않음 (수량·익절·보유 기한은 현행 그대로)
  H       : 기준 장부 + 지수(게이트 BENCH) 반대 포지션. 전날 종가 기준 투자 금액 × 헤지 비율만큼
  D-<부서>: 그 부서가 낸 티켓만으로 단독 장부 (장부 상태에 달린 한도는 그 장부 기준으로 다시 판정)
가중치가 없어 티켓이 없는 부서는 게이트 로그에 줄이 없으므로 여기서 다루지 않는다 (사전 등록 4절).
값(헤지 비율·공식 시작일·최소 표본)은 비공개 저장소 research/params/R-023-1.json 에서 읽는다. 못 읽으면 종료 코드 78.
엔진·체결 계산은 scripts/research/engine.py, 지표·판정 문구는 research_b.py 를 그대로 쓴다. 게이트·장부는 읽기만 한다.

사용법: python scripts/research/parallel_books.py [--save]   (야후 일봉 필요 — GitHub 실행에서)
쓰는 곳(--save): data/research/parallel_books.json, docs/research/병렬장부_결과.md
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine as E  # noqa: E402
import gate as G  # noqa: E402
import research_b as B  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PARAMS = ROOT / "research" / "params" / "R-023-1.json"
KEYS = ("hedge_ratio", "official_from", "min_bundles", "min_days")
EXIT_CODE = 78
BASE, NS, H = "기준", "NS", "H"
LABEL = {BASE: "현행 규칙 다시 돌림 (비교 대상)", NS: "손절 없음", H: "지수 헤지"}
OUT_JSON = Path("data/research/parallel_books.json")
OUT_MD = Path("docs/research/병렬장부_결과.md")


def load_params(path: Path = PARAMS) -> dict:
    """사전 등록 값. 없거나 깨졌으면 기본값으로 돌지 않고 멈춘다 (engine_params 와 같은 방식)."""
    try:
        p = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(p, dict) or any(k not in p for k in KEYS):
            raise ValueError("키 없음")
        float(p["hedge_ratio"]), int(p["min_bundles"]), int(p["min_days"]), pd.Timestamp(str(p["official_from"]))
    except Exception as e:  # noqa: BLE001
        print(f"[parallel_books] 사전 등록 값을 못 읽음 ({type(e).__name__}) → 이번 실행을 건너뜀", file=sys.stderr)
        raise SystemExit(EXIT_CODE)
    return p


# ───────────── NS: 손절 없음 ─────────────
def step_open_no_stop(t: dict, day: pd.Timestamp, bar, rules: dict, holding: int) -> None:
    """현행 step_open 과 같되 손절가로는 청산하지 않는다. 익절(닿으면)·보유 기한은 그대로."""
    ds = day.strftime("%Y-%m-%d")
    op, hi, lo, cl = (float(bar[c]) for c in ("Open", "High", "Low", "Close"))
    k = t["k"]
    raw = reason = None
    if hi >= t["target"]:
        raw, reason = (max(t["target"], op) if k > 0 else t["target"]), "익절"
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


# ───────────── 장부 돌리기 ─────────────
def run_book(name: str, log: pd.DataFrame, px: dict, rules: dict, holding: int, step=None, pol: dict | None = None) -> dict:
    """research_b.run_book 과 같은 순서 (하루 진행 → 새 티켓 판정). pol 이 없으면 로그 판정을 그대로 따른다."""
    r = copy.deepcopy(rules)
    r.setdefault("costs", {})["start_date"] = "2000-01-01"     # 전 기간 같은 비용 (research_b 와 같음)
    pol = B.FOLLOW if pol is None else pol
    b, days, judged = E.new_book(), [], set()
    log = log.copy()
    if log.empty:
        return {"variant": name, "book": b, "days": days, "na": [], "changed": []}
    log["signal_date"] = log["signal_date"].astype(str)
    todo = [d for d in px[G.BENCH].index if d >= pd.Timestamp(log["signal_date"].min())]
    for day in todo:
        ds = day.strftime("%Y-%m-%d")
        with B.patched(step or E.step_open, B._ENTER):
            row = E.step_book(b, pol, day, px, r, holding)
        if row.get("equity") is not None:
            days.append(row)
        new = [x for _, x in log.iterrows() if x["signal_date"] <= ds and f"{x['signal_date']}|{x['ticker']}" not in judged]
        if new:
            E.judge_signals(b, name, pol, new, r)
            judged.update(f"{x['signal_date']}|{x['ticker']}" for x in new)
    return {"variant": name, "book": b, "days": days, "na": [], "changed": []}


def dept_rows(log: pd.DataFrame, dept: str) -> pd.DataFrame:
    """그 부서가 낸 티켓 줄만 (여러 부서가 같이 낸 줄은 각 부서에 모두 들어간다)."""
    has = log["depts"].fillna("").astype(str).map(lambda s: dept in [x.strip() for x in s.split(",")])
    return log[has]


def depts_in(log: pd.DataFrame) -> list[str]:
    out = set()
    for s in log["depts"].fillna("").astype(str):
        out.update(x.strip() for x in s.split(",") if x.strip())
    return sorted(out)


# ───────────── H: 지수 헤지 ─────────────
def hedge_days(base: dict, px: dict, rules: dict, ratio: float) -> list[dict]:
    """기준 장부의 하루 자산에 지수 반대 포지션 손익을 더한다.

    그날 헤지 손익 = −비율 × 전날 종가 기준 투자 금액 × 지수 하루 수익률. 헤지 금액을 바꾼 만큼 편도 비용(게이트와 같은 비율)을 뺀다.
    지수 일봉이 없는 날은 헤지 손익 0 으로 두고 'px_warn' 에 적는다.
    """
    c = px[G.BENCH]["Close"]
    r = copy.deepcopy(rules)
    r.setdefault("costs", {})["start_date"] = "2000-01-01"
    out, cum, prev_inv = [], 0.0, 0.0
    for d in base["days"]:
        day = pd.Timestamp(d["date"])
        warn = ""
        if day in c.index and c.index.get_loc(day) > 0:
            i = c.index.get_loc(day)
            cum -= ratio * prev_inv * (float(c.iloc[i]) / float(c.iloc[i - 1]) - 1)
        else:
            warn = G.BENCH
        inv = float(d.get("invested") or 0.0)
        cum -= abs(ratio * inv - ratio * prev_inv) * G.slip_on(r, day)
        prev_inv = inv
        out.append({"date": d["date"], "equity": round(d["equity"] + cum, 2), "invested": inv, "hedge_pnl": round(cum, 2), "px_warn": warn})
    return out


def as_hedged(base: dict, days: list[dict]) -> dict:
    return {"variant": H, "book": base["book"], "days": days, "na": [], "changed": []}


# ───────────── 비교 ─────────────
def changed_bundles(base: dict, other: dict, since: str | None) -> int:
    ch = B.diff_bundles(base, other)
    return len({s for s in ch if since is None or s >= since})


def sample_note(m: dict, days: int, p: dict) -> str:
    """기록용 표시. 판정 권한 없음 — 표본이 모자라면 숫자만 적는다."""
    if m["bundles"] < int(p["min_bundles"]) or days < int(p["min_days"]):
        return f"표본 부족 (묶음 {m['bundles']}/{int(p['min_bundles'])}, 일수 {days}/{int(p['min_days'])})"
    return "표본 충족 (기록용)"


def compare(log: pd.DataFrame, px: dict, rules: dict, holding: int, p: dict) -> dict:
    account, since = float(rules["account_usd"]), str(p["official_from"])
    base = run_book(BASE, log, px, rules, holding)
    books = {BASE: base, NS: run_book(NS, log, px, rules, holding, step=step_open_no_stop),
             H: as_hedged(base, hedge_days(base, px, rules, float(p["hedge_ratio"])))}
    labels = dict(LABEL)
    for d in depts_in(log):
        name = f"D-{d}"
        books[name] = run_book(name, dept_rows(log, d), px, rules, holding, pol={})
        labels[name] = f"부서 단독: {d}"
    out = {}
    for name, res in books.items():
        off, ref = B.metrics(res, px, since, account, set()), B.metrics(res, px, None, account, set())
        n_days = sum(1 for x in res["days"] if x["date"] >= since)
        o = {"label": labels[name], "official_from": since, "official": off, "reference": ref,
             "official_days": n_days, "note": sample_note(off, n_days, p)}
        if name == NS:
            n_ch = changed_bundles(base, res, since)
            o["changed_official"], o["changed_all"] = n_ch, changed_bundles(base, res, None)
            b_off = B.metrics(base, px, since, account, set())
            o["verdict"] = (f"증명 안 됨 (바뀐 묶음 {n_ch}/{int(p['min_bundles'])})" if n_ch < int(p["min_bundles"])
                            else B.verdict("S1", off, b_off, B.MIN_CHANGED))
        if name == H:
            o["hedge_pnl"] = res["days"][-1]["hedge_pnl"] if res["days"] else None
        out[name] = o
    return out


def render(out: dict, asof: str) -> str:
    def f(x, fmt="+.2f"):
        return "–" if x is None or (isinstance(x, float) and math.isnan(x)) else format(x, fmt)
    L = [f"# 기록용 병렬 장부 (자동 생성 {asof})", "",
         "> 사전 등록: research/prereg/R-023-1.md (결과 전 고정). 판정 권한 없음. 실전 반영은 별도 사전 등록 + 4단계 승인.",
         "> '공식' = 사전 등록 뒤 신호일만. '참고' = 전체 기간 (이미 본 기간이라 낙관 편향 있음).", "",
         "| 장부 | 표시 | 구분 | 거래·묶음 | 평균 R | 수익률 % | MDD % | 선택 효과 %p |", "|---|---|---|---|---|---|---|---|"]
    for name, o in out.items():
        for tag, m in (("공식", o["official"]), ("참고", o["reference"])):
            first = tag == "공식"
            note = o.get("verdict") or o["note"]
            L.append(f"| {(name + ' ' + o['label']) if first else ''} | {note if first else ''} | {tag} | "
                     f"{m['trades']}·{m['bundles']} | {f(m['avg_R'], '+.3f')} | {f(m['ret_pct'])} | {f(m['mdd_pct'])} | {f(m['selection_pp'])} |")
    L += ["", "- NS 의 수량은 현행과 같다 (손절 폭으로 정한 수량 그대로, 손절가 청산만 뺌).",
          "- H 의 '선택 효과' 는 기준 장부와 같은 식이라 참고만 한다. 헤지 뒤 수익률·MDD 를 본다.",
          "- D 장부는 그 부서 티켓만 넣고 한도를 다시 판정하므로 기준 장부에서 거절된 티켓이 들어올 수 있다.", ""]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args(argv)
    p = load_params()
    import run as RUN   # scripts/research/run.py 의 fetch (같은 시세 받기 방식)
    rules = yaml.safe_load(G.RULES.read_text(encoding="utf-8"))
    holding = int(yaml.safe_load(G.TUNABLE.read_text(encoding="utf-8"))["holding_days"])
    log = G.read_csv(G.LOG)
    px, info = RUN.fetch(sorted(set(log["ticker"])))
    px, _ = G.drop_unsettled(px)
    print(f"시세: {info['px_start']} ~ {info['px_end_exclusive']}, 못 받음: {', '.join(info['lost']) or '없음'}")
    out = compare(log, px, rules, holding, p)
    asof = px[G.BENCH].index[-1].strftime("%Y-%m-%d")
    md = render(out, asof)
    print(md)
    if a.save:
        OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
        OUT_JSON.write_text(json.dumps({"asof": asof, "results": out}, ensure_ascii=False, indent=1), encoding="utf-8")
        OUT_MD.write_text(md, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
