"""무작위 선정 비교 시험 — 가짜 가격만 쓰고 인터넷·실제 장부는 건드리지 않는다.

사용법: python3 tests/random_baseline_test.py   (실패하면 종료 코드 1)
"""
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
os.chdir(tempfile.mkdtemp(prefix="rb-"))
Path("firm").mkdir()
Path("firm/engine_params.yaml").write_text("random_baseline_min_picks: 40\n", encoding="utf-8")   # 가짜 기준 (1건 < 40 < 75)
import random_baseline as RB  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


# 가짜 시장: 종목 T00~T19, 30거래일. T00~T04 는 매일 +1%, 나머지 0%, SPY 0%
days = pd.bdate_range("2026-01-05", periods=30)
names = [f"T{i:02d}" for i in range(20)]
close = pd.DataFrame({t: 100 * (1.01 ** np.arange(30) if t < "T05" else np.ones(30)) for t in names}, index=days)
close["SPY"] = 100.0
opens = close.copy()
RB.S.download = lambda tickers, start: (opens, close)

Path("desk/features").mkdir(parents=True)
Path("desk/agents").mkdir(parents=True)
Path("desk/candidates").mkdir(parents=True)
sig = days[:15]
for d in sig:
    pd.DataFrame({"ticker": names}).to_csv(f"desk/features/{d:%Y-%m-%d}.csv", index=False)
# good: 매일 오르는 종목 5개, bad: 안 오르는 종목 5개 → 하루 5건 × 15일 = 75건
rows = []
for d in sig:
    rows += [{"date": f"{d:%Y-%m-%d}", "dept": "good", "ticker": t, "score": 50} for t in names[:5]]
    rows += [{"date": f"{d:%Y-%m-%d}", "dept": "bad", "ticker": t, "score": 50} for t in names[10:15]]
    rows += [{"date": f"{d:%Y-%m-%d}", "dept": "small", "ticker": "T00", "score": 50}] if d == sig[0] else []
pd.DataFrame(rows).to_csv("desk/agents/all.csv", index=False)

RB.main()
r = pd.read_csv(RB.OUT).set_index(["group", "horizon"])
g, b, s = r.loc[("good", 10)], r.loc[("bad", 10)], r.loc[("small", 10)]
check("좋은 선정 → 무작위보다 위 (100%위)", g["ai_pct_vs_random"] == 100.0 and g["ai_mean_ex"] > g["rand_mean_ex"])
check("나쁜 선정 → 무작위보다 아래 (0%위)", b["ai_pct_vs_random"] == 0.0)
check("무작위 평균 ≈ 후보군 평균 (5/20 × 좋은 종목 수익)", abs(g["rand_mean_ex"] - g["ai_mean_ex"] / 4) < 0.5)
check("75건 → '기록'", g["n_picks"] == 75 and g["status"] == "기록")
check("1건 → '표본 부족'", s["n_picks"] == 1 and s["status"] == "표본 부족")
check("20일은 데이터 부족한 날 제외", r.loc[("good", 20), "n_picks"] < 75)
# 같은 입력 → 같은 결과 (씨앗 고정)
first = Path(RB.OUT).read_text()
RB.main()
check("다시 돌려도 같은 결과", Path(RB.OUT).read_text() == first)

print("모두 통과" if not fails else f"실패 {len(fails)}개: {fails}")
sys.exit(1 if fails else 0)
