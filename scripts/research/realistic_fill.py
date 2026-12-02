"""현실 체결 비용 시뮬레이터 (B, 사전 등록 research/prereg/R-017-1.md — 결과 전 고정). 읽기 전용, AI 호출 없음, 비용 $0.

같은 거래·같은 수량을 세 가지 체결로 다시 계산해 나란히 비교한다.
  ① 이상적   : 시가 진입, 손절가·익절가 정확히, 비용 0 (갭 무시)
  ② 현재 장부: 장부에 기록된 값 그대로 (편도 0.10%, 갭이면 시가)
  ③ 현실     : ATR 기반 슬리피지(진입·손절·만기 따로) + 매도 규제 수수료 + 갭 체결
시가·원 청산가는 장부 값에서 비용을 되돌려 구한다 (gate.py 와 같은 식). 인터넷이 필요 없다 (장부만 읽음).

사용법: python scripts/research/realistic_fill.py [--save]
쓰는 곳(--save): data/research/realistic_fill.json, docs/research/현실체결_결과.md
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import sys

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gate as G  # noqa: E402  (읽기 전용 — 장부 경로만 씀)

RULES = G.RULES
REHEARSAL = G.BOOK.parent / "rehearsal"     # scripts/rehearsal.py OUT_DIR 과 같은 곳 (읽기만)
BOOKS = {"공식 섀도 장부": (G.BOOK, False),
         "리허설 (게이트 적용)": (REHEARSAL / "book_gated.csv", True),
         "리허설 (게이트 없이)": (REHEARSAL / "book_ungated.csv", True)}
OUT_JSON = Path("data/research/realistic_fill.json")
OUT_MD = Path("docs/research/현실체결_결과.md")

# ── R-017-1 2절 (고정) ──
MIN_SLIP = 0.0002
K = {"open": 0.05, "stop": 0.10, "close": 0.02}
SEC_FEE = 0.0000278
TAF_PER_SHARE, TAF_MAX = 0.000166, 8.30
SENS = (0.5, 1.0, 2.0)
MIN_N = 30
BAND_R = 0.05


def book_slip(rules: dict, day, always: bool) -> float:
    """장부에 들어간 편도 비용 비율 (gate.slip_on 과 같은 규칙. 리허설은 전 기간 적용)."""
    c = rules.get("costs") or {}
    s = float(c.get("slippage_bps") or 0) / 1e4
    if always:
        return s
    start = c.get("start_date")
    return s if s > 0 and (not start or pd.Timestamp(day) >= pd.Timestamp(str(start))) else 0.0


def slip(kind: str, atr_pct: float, mult: float = 1.0) -> float:
    return max(MIN_SLIP, K[kind] * mult * atr_pct)


def sell_fees(price: float, shares: float) -> float:
    return price * shares * SEC_FEE + min(TAF_PER_SHARE * shares, TAF_MAX)


def simulate(book: pd.DataFrame, rules: dict, always: bool, stop_atr: float, mult: float = 1.0) -> pd.DataFrame:
    """청산 거래마다 세 체결의 손익. 열: id, ticker, exit_date, reason, risk, ideal, ledger, real, slip_usd, fee_usd, gap_usd"""
    rows = []
    b = book[(book["status"] == "closed") & book["entry_date"].notna() & book["exit"].notna()]
    for r in b.itertuples():
        sh = float(r.shares)
        s_in, s_out = book_slip(rules, r.entry_date, always), book_slip(rules, r.exit_date, always)
        o = float(r.entry) / (1 + s_in)                      # 진입일 시가
        raw = float(r.exit) / (1 - s_out)                     # 비용 전 청산가 (갭이면 시가)
        stop, tgt = float(r.stop), float(r.target)
        atr = (o - stop) / stop_atr if o > stop else 0.0
        atr_pct = atr / o if o else 0.0
        reason = str(r.exit_reason)
        if reason == "손절":
            ideal_exit, kind = stop, "stop"
        elif reason == "익절":
            ideal_exit, kind = tgt, None
        else:
            ideal_exit, kind = raw, "close"
        gap = (raw - ideal_exit) * sh if reason in ("손절", "익절") else 0.0   # 손절가 아래(−)·익절가 위(+) 시가 체결
        e_real = o * (1 + slip("open", atr_pct, mult))
        x_real = raw * (1 - (slip(kind, atr_pct, mult) if kind else 0.0))
        fee = sell_fees(x_real, sh)
        real = (x_real - e_real) * sh - fee
        ideal = (ideal_exit - o) * sh
        rows.append({"id": r.id, "ticker": r.ticker, "exit_date": r.exit_date, "reason": reason,
                     "risk": float(r.risk_usd), "atr_pct": round(atr_pct * 100, 2),
                     "ideal": round(ideal, 2), "ledger": round(float(r.pnl_usd), 2), "real": round(real, 2),
                     "slip_usd": round((e_real - o) * sh + (raw - x_real) * sh, 2), "fee_usd": round(fee, 2),
                     "gap_usd": round(gap, 2)})
    return pd.DataFrame(rows)


def mdd_usd(pnl: pd.Series, dates: pd.Series) -> float:
    if pnl.empty:
        return 0.0
    cum = pnl.groupby(pd.to_datetime(dates)).sum().sort_index().cumsum()
    cum = pd.concat([pd.Series([0.0]), cum.reset_index(drop=True)])
    return round(float((cum - cum.cummax()).min()), 2)


def stats(t: pd.DataFrame, col: str) -> dict:
    if t.empty:
        return {"n": 0}
    risk = t["risk"].sum()
    return {"n": int(len(t)), "pnl": round(float(t[col].sum()), 2),
            "avg_r": round(float(t[col].sum() / risk), 3) if risk else None,
            "win": round(float((t[col] > 0).mean() * 100), 1), "mdd": mdd_usd(t[col], t["exit_date"])}


def verdict(diff_r: float | None, n: int) -> str:
    if diff_r is None:
        return "N/A"
    if diff_r < -BAND_R:
        s = "현재 장부가 비용을 과소 반영 — 페이퍼 결과가 섀도보다 나쁠 것으로 예상"
    elif diff_r > BAND_R:
        s = "현재 장부 비용 가정이 보수적"
    else:
        s = "현재 장부 비용 가정이 현실 추정과 비슷"
    return s + (" (표본 부족, 방향만 참고)" if n < MIN_N else "")


def analyze(rules: dict, books: dict | None = None) -> dict:
    stop_atr = float(rules["risk"]["stop_atr"])
    out = {}
    for name, (p, always) in (books or BOOKS).items():
        if not Path(p).exists():
            out[name] = {"n": 0, "note": "파일 없음"}
            continue
        bk = pd.read_csv(p)
        t = simulate(bk, rules, always, stop_atr)
        res = {"n": int(len(t)), "not_closed": int((bk["status"] != "closed").sum()),
               "ideal": stats(t, "ideal"), "ledger": stats(t, "ledger"), "real": stats(t, "real")}
        if len(t):
            risk = t["risk"].sum()
            res["per_trade"] = {k: round(float(t[k].mean()), 2) for k in ("slip_usd", "fee_usd", "gap_usd")}
            res["per_trade_r"] = {k: round(float(t[k].sum() / risk), 3) for k in ("slip_usd", "fee_usd", "gap_usd")}
            res["gap_count"] = int((t["gap_usd"] < -1.0).sum())   # $1 넘는 갭만 (반올림 잡음 제외)
            res["median_atr_pct"] = round(float(t["atr_pct"].median()), 2)
            res["sens"] = {str(m): stats(simulate(bk, rules, always, stop_atr, m), "real") for m in SENS}
            d = res["real"]["avg_r"] - res["ledger"]["avg_r"] if res["real"].get("avg_r") is not None else None
            res["real_minus_ledger_r"] = round(d, 3) if d is not None else None
            res["verdict"] = verdict(d, len(t))
            res["trades"] = t.to_dict("records")
        out[name] = res
    return out


def fmt_md(res: dict, asof: str) -> str:
    L = [f"# 현실 체결 비용 시뮬레이터 결과 ({asof})", "",
         "> 사전 등록 `research/prereg/R-017-1.md` (결과 전 고정). 기록용 — 판정 권한 없음. 도구: `scripts/research/realistic_fill.py`",
         "> ① 이상적 = 손절가·익절가 정확히·비용 0 · ② 현재 장부 = 기록 그대로(편도 0.10%) · ③ 현실 = ATR 슬리피지 + 매도 규제 수수료 + 갭", ""]
    L += ["## 1. 나란히 비교 (청산 거래만)", "",
          "| 표본 | 거래 | ① 이상적 손익 / 평균 R | ② 현재 장부 | ③ 현실 | ③−② 평균 R | MDD($) ①/②/③ |",
          "|---|---|---|---|---|---|---|"]
    for name, r in res.items():
        if not r.get("n"):
            L.append(f"| {name} | 0 | – | – | – | – | – |")
            continue
        f = lambda s: f"${s['pnl']:,.0f} / {s['avg_r']:+.3f}R"
        L.append(f"| {name} | {r['n']} | {f(r['ideal'])} | {f(r['ledger'])} | {f(r['real'])} | "
                 f"{r['real_minus_ledger_r']:+.3f}R | {r['ideal']['mdd']:,.0f} / {r['ledger']['mdd']:,.0f} / {r['real']['mdd']:,.0f} |")
    L += ["", "## 2. 거래당 현실 비용 분해 (③ 기준)", "",
          "| 표본 | 슬리피지 | 규제 수수료 | 갭(손절가 아래·익절가 위 시가) | 갭 손절 건수 | ATR% 중앙값 |", "|---|---|---|---|---|---|"]
    for name, r in res.items():
        if r.get("n"):
            p, pr = r["per_trade"], r["per_trade_r"]
            L.append(f"| {name} | ${p['slip_usd']:,.2f} ({pr['slip_usd']:+.3f}R) | ${p['fee_usd']:,.2f} ({pr['fee_usd']:+.3f}R) | "
                     f"${p['gap_usd']:,.2f} ({pr['gap_usd']:+.3f}R) | {r['gap_count']} | {r['median_atr_pct']}% |")
    L += ["", "- 슬리피지는 비용이라 양수 = 손해. 갭은 손익 기준이라 음수 = 손해", "",
          "## 3. 민감도 (슬리피지 계수 0.5배·1배·2배, 사전 등록 값만)", "",
          "| 표본 | 0.5배 평균 R | 1배 | 2배 |", "|---|---|---|---|"]
    for name, r in res.items():
        if r.get("n"):
            s = r["sens"]
            L.append(f"| {name} | {s['0.5']['avg_r']:+.3f} | {s['1.0']['avg_r']:+.3f} | {s['2.0']['avg_r']:+.3f} |")
    L += ["", "## 4. Alpaca 페이퍼 판단용 요약 (사전 등록 3절 문구 규칙)", ""]
    for name, r in res.items():
        if r.get("n"):
            L.append(f"- **{name}** ({r['n']}건): {r['verdict']} (③−② {r['real_minus_ledger_r']:+.3f}R, "
                     f"① 대비 현실 비용 총 {r['real']['avg_r'] - r['ideal']['avg_r']:+.3f}R)")
    L += ["", "## 5. 한계", "- 일봉만 사용 — 실제 스프레드·장중 체결 순서 모름. 가정치는 페이퍼 실제 체결가로 검증 예정",
          "- 리허설은 과거 재현(공식 성적 아님). 공식 섀도 장부는 11-10 이전 체결이 비용 0 으로 기록됨", ""]
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args()
    rules = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    res = analyze(rules)
    asof = max((str(t["exit_date"]) for r in res.values() for t in r.get("trades", [])), default="–")
    md = fmt_md(res, asof)
    print(md)
    if a.save:
        OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
        slim = {k: {kk: vv for kk, vv in v.items() if kk != "trades"} for k, v in res.items()}
        OUT_JSON.write_text(json.dumps({"asof": asof, "prereg": "R-017-1", "books": slim}, ensure_ascii=False, indent=1) + "\n",
                            encoding="utf-8")
        OUT_MD.write_text(md + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
