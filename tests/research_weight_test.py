"""부서 채점판·비중 공식 되돌려보기 시험 — 가짜 장부만 쓴다 (인터넷·실제 장부 안 씀).
사용법: python3 tests/research_weight_test.py   (실패하면 종료 코드 1)
"""
import sys
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research"))
import dept_board as DB  # noqa: E402
import weight_sim as WS  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


def fake() -> pd.DataFrame:
    rows = []
    dates = pd.bdate_range("2026-09-01", periods=40)
    for i, t in enumerate(dates):
        for dept, ex in [("earnings-ai", 1.0), ("analyst-desk", -1.0), ("swing-lab", 3.0), ("chart-rules", 0.0)]:
            for j, tk in enumerate(["AAA", "BBB", "CCC"]):
                late = i >= 30   # 마지막 10일은 아직 10일 성적 미확정
                rows.append({"date": t.strftime("%Y-%m-%d"), "dept": dept, "ticker": f"{tk}{dept[:2].upper()}",
                             "score": 3 - j, "ex_5": ex, "ret_5": ex - 1, "ex_10": None if late else ex + j * 0.1,
                             "ret_10": None if late else ex - 1, "ex_20": None, "ret_20": None})
    return pd.DataFrame(rows)


df = fake()
# 채점판
rows = {r["dept"]: r for r in DB.build(df, {"weight_swing-lab": 0.0}, {"params": {"weight_swing-lab": {"max": 0.0}}})}
check("신호일 단위 표본", rows["swing-lab"]["h10"]["days"] == 30 and rows["swing-lab"]["h10"]["n"] == 90)
check("진행도는 20에서 멈춤", rows["swing-lab"]["progress"] == 20)
check("자료 없는 부서는 0", rows["chart-ai"]["h10"]["days"] == 0 and rows["chart-ai"]["h10"]["mean"] is None)
check("평균 = 신호일 평균의 평균", abs(rows["swing-lab"]["h10"]["mean"] - 3.1) < 1e-9)
check("20일 미확정은 빈칸", rows["earnings-ai"]["h20"]["days"] == 0)
check("상한 0 표시", rows["swing-lab"]["weight_max"] == 0.0)

# 축소 추정
w = WS.shrink_weights(df.assign(date=pd.to_datetime(df["date"])))
check("B: 성적 좋은 부서 비중이 가장 큼", max(w, key=w.get) == "swing-lab")
check("B: 음수 점수 부서는 0 아니면 작음", w["analyst-desk"] <= w["earnings-ai"])
check("B: 합 1", abs(sum(w.values()) - 1) < 1e-9)
check("B: 자료 없으면 S0", WS.shrink_weights(df.iloc[0:0]) == WS.S0)
c = WS.cap_weights({**{d: 0.0 for d in WS.DEPTS}, "swing-lab": 1.0}, WS.S0)
check("C: 한 주에 크게 못 움직임", c["swing-lab"] < 0.25 and abs(sum(c.values()) - 1) < 1e-9)

# 미래 자료 금지: 첫 11영업일 안에는 B 가 S0 그대로
res = WS.simulate(df)
check("B: 초기엔 S0 (미래 자료 안 씀)", res["B"]["weights"][0] == {"week_start": "2026-09-01", **{d: WS.S0[d] for d in WS.DEPTS}})
check("S0 는 실적 AI·데스크만 고름", set(res["S0"]["dept_share"]) <= {"earnings-ai", "analyst-desk"})
check("재현성", WS.simulate(df) == res)
check("확정 신호일만 성과에 셈", res["S0"]["days"] == 30)

print("실패 0건" if not fails else f"실패 {len(fails)}건: {fails}")
sys.exit(1 if fails else 0)
