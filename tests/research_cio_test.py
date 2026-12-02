"""CIO 자본 배분(국면·Thompson sampling·가상 장부) 시험 — 가짜 자료만 (인터넷·실제 장부·AI 호출 없음).
사용법: python3 tests/research_cio_test.py   (실패하면 종료 코드 1)
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research" / "cio"))
import cio as C  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


# ── 1. 국면 ──
idx = pd.bdate_range("2025-01-01", periods=400)
up = pd.Series(np.linspace(100, 200, 400), index=idx)
down = pd.Series(np.linspace(200, 100, 400), index=idx)
vix = pd.Series(30.0, index=idx)
r = C.regimes(up, vix)
check("200일 전은 미확인", r["trend"].iloc[100] == C.NA)
check("꾸준한 상승 → 상승", r["trend"].iloc[-1] == "상승")
check("꾸준한 하락 → 하락", C.regimes(down, vix)["trend"].iloc[-1] == "하락")
mix = up.copy()
mix.iloc[-5:] = mix.iloc[-200:].mean() - 20       # 종가만 200일선 아래로
check("종가 < 200일선, 50일선 > 200일선 → 전환", C.regimes(mix, vix)["trend"].iloc[-1] == "전환")
check("VIX 30 → 높음, 칸 이름", r["vix_bucket"].iloc[-1] == "높음" and r["cell"].iloc[-1] == "상승/VIX높음")
check("VIX 12 → 낮음, 20 → 보통", C.regimes(up, pd.Series(12.0, index=idx))["vix_bucket"].iloc[-1] == "낮음"
      and C.regimes(up, pd.Series(20.0, index=idx))["vix_bucket"].iloc[-1] == "보통")
check("VIX 없으면 칸 미확인", C.regimes(up, pd.Series(dtype=float))["cell"].iloc[-1] == C.NA)

# ── 2·3. 성공 기록·Thompson ──
rng = np.random.default_rng(0)
days = pd.bdate_range("2026-07-01", periods=60).strftime("%Y-%m-%d")
rows = []
for d in days:
    for dept, m in (("good", 1.5), ("bad", -1.5)):
        for j in range(6):
            rows.append({"date": d, "dept": dept, "ticker": f"T{j}", "score": 50 + j, "ret_10": m + 0.5, "ex_10": m + rng.normal(0, 0.5)})
sc = pd.DataFrame(rows)
pk = C.picks(sc)
check("하루 상위 5개만", (pk.groupby(["date", "dept"]).size() == 5).all())
check("결과는 신호일 + 10영업일에 확정", pk["known_on"].iloc[0] == str((pd.Timestamp(days[0]) + pd.offsets.BDay(10)).date()))
reg = pd.DataFrame({"trend": "상승", "vix": 18.0, "vix_bucket": "보통", "cell": "상승/VIX보통이하"}, index=pd.Index(list(days), name="date"))
w = C.allocate(pk, reg, set(), "t")
first = w[w["date"] == days[0]]
check("첫날(확정 기록 0) → 사전분포 같아 비중 거의 반반", abs(first.set_index("analyst").at["good", "weight"] - 0.5) < 0.05)
last = w[w["date"] == days[-1]].set_index("analyst")
check("기록이 쌓이면 잘한 애널리스트에 비중 집중", last.at["good", "weight"] > 0.95)
check("비중 합 = 1", np.allclose(w.groupby("date")["weight"].sum(), 1.0))
D = days[20]
post = C.posteriors(pk, D, "상승/VIX보통이하", reg["cell"].to_dict(), ["good"])
n_ok = int(((pk["known_on"] <= D) & (pk["dept"] == "good")).sum())
check("그날까지 확정된 기록만 사용 (미래 정보 없음)", post["good"][2] == n_ok)
pk2 = pk.copy()
pk2.loc[pk2["date"] > D, "success"] = 0.0
check("미래 결과를 바꿔도 그날 비중 불변",
      np.isclose(C.allocate(pk, reg, set(), "t").query("date == @D")["weight"].to_numpy(),
                 C.allocate(pk2, reg, set(), "t").query("date == @D")["weight"].to_numpy()).all())
check("같은 날 다시 돌려도 같은 비중 (씨앗 고정)", C.thompson(post | {"bad": (2.0, 9.0, 0)}, D) == C.thompson(post | {"bad": (2.0, 9.0, 0)}, D))
check("기록한 날짜는 다시 계산 안 함", len(C.allocate(pk, reg, set(days), "t")) == 0)
check("국면 기록 없는 날은 건너뜀 (야후 장애 대비)", len(C.allocate(pk, reg.iloc[:10], set(), "t")["date"].unique()) == 10)
check("--no-prices 면 미확인으로 처리", (C.allocate(pk, reg.iloc[:0], set(), "t", need_regime=False)["cell"] == C.NA).all())
# 다른 칸 기록은 1/4 만 빌림
cell_of = {d: ("하락/VIX높음" if i % 2 else "상승/VIX보통이하") for i, d in enumerate(days)}
p_in = C.posteriors(pk, days[-1], "상승/VIX보통이하", cell_of, ["good"])["good"]
known = pk[(pk["known_on"] <= days[-1]) & (pk["dept"] == "good")]
s_in = known[known["date"].map(cell_of) == "상승/VIX보통이하"]["success"].sum()
s_out = known[known["date"].map(cell_of) != "상승/VIX보통이하"]["success"].sum()
check("다른 국면 기록은 0.25 배로 빌림", np.isclose(p_in[0], 1 + s_in + 0.25 * s_out))

# ── 4·5. 장부·판정 ──
bk = C.book(w, pk)
check("가상 장부: CIO 가 같은 비중보다 나음 (잘한 쪽 집중)", bk["cio"].sum() > bk["ew"].sum())
g = bk.iloc[0]
check("하루 기여 = 비중 × (ret_10 − 0.20) ÷ 10", np.isclose(g["ew"], (0.5 * (2.0 - 0.2) + 0.5 * (-1.0 - 0.2)) / 10))
pend = pk.copy()
pend.loc[pend["date"] == days[-1], "ret_10"] = np.nan
check("결과 미확정 날은 장부에서 뺌", days[-1] not in set(C.book(w, pend)["date"]))
ev = C.evaluate(bk, True)
check("공식 구간(11-25~) 표본 없음 → 판단 보류", ev["verdict"].startswith("판단 보류"))
bk2 = bk.assign(date=pd.bdate_range("2026-12-01", periods=len(bk)).strftime("%Y-%m-%d"))
ev2 = C.evaluate(bk2, True)
check("공식 표본 충분 + CIO 확실히 우세 → 기준 충족", ev2["verdict"] == "기준 충족" and ev2["ci_lo"] > 0)
check("MDD 계산 (−10% 한 번 → 10%)", np.isclose(C.mdd(pd.Series([5.0, -10.0, 1.0])), 10.0))

print(f"\n실패 {len(fails)}건" if fails else "\n전부 통과")
sys.exit(1 if fails else 0)
