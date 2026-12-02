"""연구 B·손절 연구 그림자 장부 시험 — 가짜 시세만 쓴다 (인터넷·실제 장부·AI 호출 없음).
사용법: python3 tests/research_b_test.py   (실패하면 종료 코드 1)
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research"))
import research_b as B  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


RULES = yaml.safe_load((REPO / "firm/gate_rules.yaml").read_text(encoding="utf-8"))
DAYS = pd.bdate_range("2026-06-01", "2026-12-31")


def frame(close, wick=None):
    c = pd.Series(close, index=DAYS[: len(close)])
    lo = c * 0.99
    if wick is not None:
        for d, v in wick.items():
            lo[pd.Timestamp(d)] = v
    return pd.DataFrame({"Open": c.shift(1).fillna(c), "High": c * 1.01, "Low": lo, "Close": c})


def market(spy_trend=0.0, vix_level=15.0, n=len(DAYS), seed=0):
    rng = np.random.default_rng(seed)
    spy_r = rng.normal(spy_trend, 0.005, n)
    spy = 500 * np.cumprod(1 + spy_r)
    px = {"SPY": frame(spy), "^VIX": frame(np.full(n, vix_level))}
    for i, (tk, beta) in enumerate([("LOW1", 0.3), ("LOW2", 0.4), ("HIGH1", 2.5), ("HIGH2", 2.5)]):
        r = beta * spy_r + rng.normal(0, 0.002, n)
        px[tk] = frame(100 * np.cumprod(1 + r))
    return px


def log_for(px, tickers, dates):
    rows = []
    for d in dates:
        for t in tickers:
            c = float(px[t]["Close"][pd.Timestamp(d)])
            rows.append({"signal_date": d, "ticker": t, "composite": 0.5, "depts": "x", "decision": "통과", "fails": "",
                         "warns": "", "sector": f"S{t}", "earnings": "", "entry_plan": c, "stop_plan": c * 0.97,
                         "target_plan": c * 1.06, "shares_plan": 100, "risk_usd": 300, "atr_pct": 2, "rr": 2, "risk_scale": 1.0})
    return pd.DataFrame(rows)


# 1. S2 종가 손절: 장중 꼬리만 손절가 아래, 종가는 위 → 현행은 손절, S2 는 버팀
px = market()
d0 = "2026-11-02"
i = DAYS.get_loc(pd.Timestamp(d0))
wick_day = DAYS[i + 2].strftime("%Y-%m-%d")
c = px["LOW1"]["Close"].copy()
px["LOW1"] = frame(c.to_numpy(), wick={wick_day: float(c.iloc[i + 2]) * 0.80})
log = log_for(px, ["LOW1"], [d0])
base = B.run_book("현행", log, px, RULES, 10)
s2 = B.run_book("S2", log, px, RULES, 10)
tb, t2 = base["book"]["trades"][0], s2["book"]["trades"][0]
check("현행: 장중 꼬리에 손절", tb["reason"] == "손절" and tb["exit_date"] == wick_day)
check("S2: 종가가 위면 손절 안 함", t2["exit_date"] != wick_day)
check("S2 바뀐 묶음 잡힘", B.diff_bundles(base, s2) == {d0})

# 2. S1 손절 2.5×ATR: 1R 금액 같고 수량 줄어듦
s1 = B.run_book("S1", log, px, RULES, 10)
t1 = s1["book"]["trades"][0]
check("S1 손절폭 넓음 → 수량 적음", t1["shares"] < tb["shares"] and t1["entry"] - t1["stop"] > tb["entry"] - tb["stop"])

# 3. R-013-1 국면 필터: SPY 하락 추세 → 수량 절반
down = market(spy_trend=-0.004, seed=1)
log2 = log_for(down, ["LOW1", "LOW2"], ["2026-11-02"])
b0, r1 = B.run_book("현행", log2, down, RULES, 10), B.run_book("R-013-1", log2, down, RULES, 10)
check("하락장 조건 참", B.regime_cut(down, "2026-11-02") is True)
check("국면 필터: 수량 절반(버림)", all(y["shares"] == x["shares"] // 2 for x, y in zip(b0["book"]["trades"], r1["book"]["trades"])))
check("국면 필터: 바뀐 신호일 기록", r1["changed"] == ["2026-11-02"])
up = market(spy_trend=0.003, seed=2)
check("상승장·VIX 평탄 → 조건 거짓", B.regime_cut(up, "2026-11-02") is False)
vix_spike = market(spy_trend=0.003, seed=2)
v = vix_spike["^VIX"]["Close"].to_numpy().copy()
j = DAYS.get_loc(pd.Timestamp("2026-11-02"))
v[j] = v[j - 5] * 1.25
vix_spike["^VIX"] = frame(v)
check("VIX 5일 +25% → 조건 참", B.regime_cut(vix_spike, "2026-11-02") is True)
no_vix = {k: x for k, x in up.items() if k != "^VIX"}
check("VIX 없음 → N/A", B.regime_cut(no_vix, "2026-11-02") is None)

# 4. R-013-2 베타 상한: 고베타 종목이 상한을 넘기면 건너뜀
check("베타 추정 (≈2.5)", 2.0 < B.beta_of(up, "HIGH1", "2026-11-02") < 3.0)
log3 = log_for(up, ["HIGH1", "HIGH2", "LOW1"], ["2026-11-02"])
r2 = B.run_book("R-013-2", log3, up, RULES, 10)
st = {t["ticker"]: t["status"] for t in r2["book"]["trades"]}
check("베타 상한: 일부 고베타 건너뜀", "cancelled" in st.values() and r2["changed"] == ["2026-11-02"])
check("베타 상한: 저베타는 진입", st["LOW1"] != "cancelled")

# 5. 판정 문구·끝까지
out = B.compare(log3, up, RULES, 10)
check("4개 연구 모두 결과", set(out) == {"R-013-1", "R-013-2", "S1", "S2"})
check("바뀐 묶음 30개 미만 → 증명 안 됨", all(o["verdict"].startswith("증명 안 됨") for o in out.values()))
check("공식 시작일 고정", out["R-013-1"]["official_from"] == "2026-11-24" and out["S1"]["official_from"] == "2026-11-25")
md = B.render(out, "2026-11-30")
check("결과 문서에 4개 연구", all(k in md for k in ("R-013-1", "R-013-2", "S1", "S2")))
check("개선 후보 판정 계산", B.verdict("R-013-2", {"mdd_pct": -3.0, "ret_pct": 1.0}, {"mdd_pct": -5.0, "ret_pct": 1.5}, 30) == "개선 후보")
check("수익 손해가 크면 개선 아님", B.verdict("R-013-2", {"mdd_pct": -3.0, "ret_pct": 0.0}, {"mdd_pct": -5.0, "ret_pct": 1.5}, 30) == "개선 아님")
check("S 연구: 수익↑·MDD 같음 → 개선 후보", B.verdict("S1", {"mdd_pct": -5.0, "ret_pct": 2.0}, {"mdd_pct": -5.0, "ret_pct": 1.0}, 31) == "개선 후보")
check("R 연구엔 수익↑ 규칙 없음 (사전 등록대로)", B.verdict("R-013-1", {"mdd_pct": -5.0, "ret_pct": 2.0}, {"mdd_pct": -5.0, "ret_pct": 1.0}, 31) == "개선 아님")

print(f"\n실패 {len(fails)}건" if fails else "\n전부 통과")
sys.exit(1 if fails else 0)
