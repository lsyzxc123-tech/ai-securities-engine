"""현실 체결 비용 시뮬레이터(scripts/research/realistic_fill.py) 시험 — 가짜 장부만 (인터넷·AI 없음).

  python tests/research_fill_test.py
"""
import sys
import tempfile
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "research"))
import realistic_fill as R  # noqa: E402

FAILS = []


def ok(c, name):
    print(("통과 " if c else "실패 ") + name)
    if not c:
        FAILS.append(name)


RULES = {"risk": {"stop_atr": 1.5}, "costs": {"slippage_bps": 10, "start_date": "2026-11-10"}}
s = 0.001
# 시가 100, ATR 2 → 손절 97, 익절 106. 수량 100, 1R $300
rows = [
    # 1) 손절, 비용 적용 전(11-05): 장부 = 손절가 그대로
    dict(id="a", ticker="A", status="closed", entry_date="2026-11-05", entry=100.0, stop=97.0, target=106.0, shares=100,
         risk_usd=300.0, exit_date="2026-11-06", exit=97.0, exit_reason="손절", pnl_usd=-300.0),
    # 2) 갭 손절, 비용 적용 후: 시가 95 로 체결
    dict(id="b", ticker="B", status="closed", entry_date="2026-11-11", entry=100.0 * (1 + s), stop=97.0, target=106.0, shares=100,
         risk_usd=300.0, exit_date="2026-11-12", exit=95.0 * (1 - s), exit_reason="손절",
         pnl_usd=(95.0 * (1 - s) - 100.0 * (1 + s)) * 100),
    # 3) 익절
    dict(id="c", ticker="C", status="closed", entry_date="2026-11-11", entry=100.0 * (1 + s), stop=97.0, target=106.0, shares=100,
         risk_usd=300.0, exit_date="2026-11-13", exit=106.0 * (1 - s), exit_reason="익절",
         pnl_usd=(106.0 * (1 - s) - 100.0 * (1 + s)) * 100),
    # 4) 만기 종가 101
    dict(id="d", ticker="D", status="closed", entry_date="2026-11-11", entry=100.0 * (1 + s), stop=97.0, target=106.0, shares=100,
         risk_usd=300.0, exit_date="2026-11-20", exit=101.0 * (1 - s), exit_reason="보유기간 만료",
         pnl_usd=(101.0 * (1 - s) - 100.0 * (1 + s)) * 100),
    dict(id="e", ticker="E", status="open", entry_date="2026-11-20", entry=50.0, stop=48.0, target=54.0, shares=10,
         risk_usd=20.0, exit_date=None, exit=None, exit_reason=None, pnl_usd=None),
]
bk = pd.DataFrame(rows)
t = R.simulate(bk, RULES, False, 1.5).set_index("id")
ok(len(t) == 4, "청산 거래만 계산 (보유 중 제외)")
ok(abs(t.at["a", "ideal"] + 300) < 1e-6 and abs(t.at["b", "ideal"] + 300) < 1e-6, "이상적: 손절가 정확히 (갭 무시)")
ok(abs(t.at["b", "gap_usd"] + 200) < 1e-6, "갭 손절: 손절가 97 아래 시가 95 → −$200")
ok(abs(t.at["c", "ideal"] - 600) < 1e-6 and t.at["c", "gap_usd"] == 0, "익절: 익절가 정확히, 갭 0")
ok(abs(t.at["d", "ideal"] - 100) < 1e-6, "만기: 종가 101 → +$100")
atr_pct = 2 / 100
e_real = 100 * (1 + max(R.MIN_SLIP, 0.05 * atr_pct))
x_real = 95 * (1 - max(R.MIN_SLIP, 0.10 * atr_pct))
fee = x_real * 100 * R.SEC_FEE + min(R.TAF_PER_SHARE * 100, R.TAF_MAX)
ok(abs(t.at["b", "real"] - ((x_real - e_real) * 100 - fee)) < 0.01, "현실: 진입·손절 슬리피지 + 규제 수수료")
ok(t.at["c", "real"] < t.at["c", "ideal"] and abs(t.at["c", "real"] - ((106 - e_real) * 100 - R.sell_fees(106, 100))) < 0.01,
   "익절은 지정가 — 청산 슬리피지 0, 진입 슬리피지만")
ok((t["real"] <= t["ideal"] + 1e-9).all(), "현실 ≤ 이상적 (모든 거래)")
ok(abs(t.at["a", "ledger"] - t.at["a", "ideal"]) < 1e-6, "비용 적용 전 장부 = 이상적")

with tempfile.TemporaryDirectory() as d:
    p = Path(d) / "b.csv"
    bk.to_csv(p, index=False)
    res = R.analyze(RULES, {"가짜": (p, False)})["가짜"]
    ok(res["n"] == 4 and res["not_closed"] == 1, "표본 수·미청산 수")
    ok(res["sens"]["2.0"]["avg_r"] < res["sens"]["1.0"]["avg_r"] < res["sens"]["0.5"]["avg_r"], "민감도: 슬리피지 클수록 나쁨")
    ok("표본 부족" in res["verdict"], "30건 미만 → '표본 부족' 표시")
    ok(res["gap_count"] == 1, "갭 손절 1건")
    md = R.fmt_md({"가짜": res}, "2026-11-20")
    ok("나란히 비교" in md and "페이퍼 판단용" in md, "보고서 절")

ok(R.verdict(-0.06, 40).startswith("현재 장부가 비용을 과소") and R.verdict(0.0, 40).endswith("비슷")
   and R.verdict(0.06, 40).endswith("보수적"), "요약 문구 규칙 (±0.05R)")
ok(R.mdd_usd(pd.Series([-100, 50, -200]), pd.Series(["2026-11-01", "2026-11-02", "2026-11-03"])) == -250, "실현 손익 MDD")

print(f"\n{'모두 통과' if not FAILS else f'실패 {len(FAILS)}개: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
