"""리스크 데스크 그림자 장부(scripts/research/risk_desk.py) 시험 — 가짜 시세만 (인터넷·실제 장부·AI 없음).
사용법: python3 tests/research_risk_desk_test.py   (실패하면 종료 코드 1)
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research"))
import risk_desk as R  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


RULES = yaml.safe_load((REPO / "firm/gate_rules.yaml").read_text(encoding="utf-8"))
DAYS = pd.bdate_range("2026-06-01", "2026-12-31")


def frame(close):
    c = pd.Series(close, index=DAYS[: len(close)])
    return pd.DataFrame({"Open": c.shift(1).fillna(c), "High": c * 1.01, "Low": c * 0.99, "Close": c})


def market(seed=0, n=len(DAYS)):
    rng = np.random.default_rng(seed)
    spy_r = rng.normal(0.0005, 0.006, n)
    common = rng.normal(0, 0.015, n)
    px = {"SPY": frame(500 * np.cumprod(1 + spy_r))}
    for tk in ("TW1", "TW2", "TW3"):                       # 서로 상관 매우 높음 (같은 요인)
        px[tk] = frame(100 * np.cumprod(1 + common + rng.normal(0, 0.002, n)))
    for tk in ("IND1", "IND2", "IND3", "IND4"):             # 서로 독립
        px[tk] = frame(100 * np.cumprod(1 + rng.normal(0.0003, 0.012, n)))
    return px


def log_for(px, tickers, dates, sector=None):
    rows = []
    for d in dates:
        for t in tickers:
            c = float(px[t]["Close"][pd.Timestamp(d)])
            rows.append({"signal_date": d, "ticker": t, "composite": 0.5, "depts": "x", "decision": "통과", "fails": "",
                         "warns": "", "sector": sector or f"S{t}", "earnings": "", "entry_plan": c, "stop_plan": c * 0.97,
                         "target_plan": c * 1.06, "shares_plan": 100, "risk_usd": 300, "atr_pct": 2, "rr": 2, "risk_scale": 1.0})
    return pd.DataFrame(rows)


px = market()
d0 = "2026-11-02"

# 1. 상관 계산·묶음 제한
check("상관 높음 (TW1·TW2 > 0.7)", (R.corr_of(px, "TW1", "TW2", d0) or 0) > 0.7)
check("상관 낮음 (IND1·IND2 < 0.7)", abs(R.corr_of(px, "IND1", "IND2", d0) or 1) < 0.7)
check("자료 40일 미만 → None", R.corr_of(px, "TW1", "TW2", "2026-06-20") is None)
log = log_for(px, ["TW1", "TW2", "TW3"], [d0])
base, rd2 = R.run_book("현행", log, px, RULES, 10), R.run_book("RD-2", log, px, RULES, 10)
st = {t["ticker"]: t["status"] for t in rd2["book"]["trades"]}
check("RD-2: 상관 묶음 3번째 종목 취소", list(st.values()).count("cancelled") == 1 and st["TW3"] == "cancelled")
check("RD-2: 바뀐 신호일 기록", rd2["changed"] == [d0])
check("현행은 3종목 모두 진입", all(t["status"] != "cancelled" for t in base["book"]["trades"]))

# 2. 섹터 비중 30% — 같은 섹터 3종목(종목당 최대 15%)이면 3번째가 넘음
log_s = log_for(px, ["IND1", "IND2", "IND3"], [d0], sector="Tech")
rd1 = R.run_book("RD-1", log_s, px, RULES, 10)
check("RD-1: 섹터 30% 넘는 종목 취소", any(t["status"] == "cancelled" and "섹터 비중" in t["reason"] for t in rd1["book"]["trades"]))
log_d = log_for(px, ["IND1", "IND2", "IND3"], [d0])
check("RD-1: 섹터가 다르면 취소 없음", all(t["status"] != "cancelled" for t in R.run_book("RD-1", log_d, px, RULES, 10)["book"]["trades"]))

# 3. 낙폭 서킷브레이커 (히스테리시스)
eq = [("d1", 100.0), ("d2", 95.0)]
check("−5% → 중지 아님", R.dd_state(eq, False)[0] is False)
check("−6% 이하 → 중지", R.dd_state([("d1", 100.0), ("d2", 93.9)], False)[0] is True)
check("중지 중 −4% → 계속 중지", R.dd_state([("d1", 100.0), ("d2", 96.0)], True)[0] is True)
check("중지 중 −2.9% → 재개", R.dd_state([("d1", 100.0), ("d2", 97.1)], True)[0] is False)

# 4. 변동성 타깃
calm = [(str(i), 100000 * (1 + 0.0005) ** i) for i in range(25)]
rng = np.random.default_rng(3)
wild = [(str(i), v) for i, v in enumerate(100000 * np.cumprod(1 + rng.normal(0, 0.03, 25)))]
check("기록 10일 미만 → 1.0", R.vol_scale(calm[:5]) == 1.0)
check("잔잔하면 1.0 (키우지 않음)", R.vol_scale(calm) == 1.0)
check("크게 흔들리면 0.5", R.vol_scale(wild) == 0.5)
t = {"status": "open", "shares": 101, "per": 2.0, "entry": 50.0, "vscale": 0.5}
orig = R._ENTER
R._ENTER = lambda *a, **k: 101 * 50.0
spent = R.enter_scaled(t, None, None, None, None, None)
R._ENTER = orig
check("RD-4 수량 축소 (버림)", t["shares"] == 50 and t["risk_usd"] == 100.0 and spent == 50 * 50.0)

# 5. 끝까지·판정 문구
out = R.compare(log, px, RULES, 10)
check("5개 결과", set(out) == {"RD-1", "RD-2", "RD-3", "RD-4", "RD-ALL"})
check("공식 시작일 2026-11-26 → 공식 표본 0 → 증명 안 됨", all(o["verdict"].startswith("증명 안 됨") for o in out.values()))
check("취소 사유 집계", out["RD-2"]["cancel_reasons"].get("상관") == 1)
md = R.render(out, "2026-11-30")
check("결과 문서: 제목·승인 전 표시·사유 절", "리스크 데스크" in md and "승인 전" in md and "취소·축소 사유" in md)

print(f"\n실패 {len(fails)}건" if fails else "\n전부 통과")
sys.exit(1 if fails else 0)
