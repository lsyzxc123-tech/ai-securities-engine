"""R-020-1 표본 충분성 표 시험 — 가짜 자료와 손 계산 값만 쓴다 (인터넷·AI 호출 없음, 장부는 읽기만).
사용법: python3 tests/research_sufficiency_test.py   (실패하면 종료 코드 1)
"""
import hashlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research"))
import sample_sufficiency as S  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


def near(a, b, tol=1e-3):
    return a is not None and abs(a - b) <= tol


# 1. MinTRL 손 계산 대조 — 관측 [0,1,2,3,4]×2
#    평균 2, 표본 분산 20/9 → 샤프 1.3416, 치우침 0, 첨도 6.8/4 = 1.7
#    MinTRL = 1 + (1 + (0.7/4)×1.8) × (1.645²/1.8) = 1 + 1.315 × 1.50335 = 2.9769
m = S.min_trl([0, 1, 2, 3, 4] * 2)
check("MinTRL 손 계산 (대칭 표본): 샤프 1.3416·치우침 0·첨도 1.7·MinTRL 2.9769",
      near(m["sr"], 1.3416) and near(m["skew"], 0.0) and near(m["kurt"], 1.7) and near(m["mintrl"], 2.9769))
check("필요 3 · 모자람 0 (관측 10개가 이미 넘음)", m["need"] == 3 and m["short"] == 0)

# 2. 치우친 표본 손 계산 — [-1]×5, [1]×4, [4]: 평균 0.3, Σd²=24.1 → 샤프 0.18333, 치우침 4.104/2.41^1.5 = 1.0969, 첨도 3.4892
#    MinTRL = 1 + (1 − 1.0969×0.18333 + (2.4892/4)×0.03361) × (1.645/0.18333)² = 67.005
m = S.min_trl([-1] * 5 + [1] * 4 + [4])
check("MinTRL 손 계산 (치우친 표본): 67.005 → 필요 68 · 모자람 58",
      near(m["sr"], 0.18333, 1e-4) and near(m["skew"], 1.0969) and near(m["kurt"], 3.4892) and near(m["mintrl"], 67.005, 5e-3)
      and m["need"] == 68 and m["short"] == 58)

# 3. 표시 규칙
m = S.min_trl([1, 2, 3, 4, 5, 6, 7, 8, 9])
check("관측 9개 → '계산 불가 (표본 10개 미만)', 숫자 없음", m["note"] == S.NA_FEW and m["mintrl"] is None and m["n"] == 9)
m = S.min_trl([-1, 1] * 5)
check("샤프 0 → '계산 불가 (관측 성적이 기준 이하 …)'", m["note"] == S.NA_SR and m["mintrl"] is None)
m = S.min_trl([-2, 1] * 5)
check("샤프 음수 → 같은 문구", m["note"] == S.NA_SR and m["short"] is None)
check("빈 값(NaN)은 관측에서 뺀다", S.min_trl([float("nan")] * 3 + [0, 1, 2, 3, 4] * 2)["n"] == 10)

# 4. 섀도 장부 묶음: 같은 진입일 = 1개, 값 = Σ손익 ÷ Σ계획 1R, 보유 중은 뺌
book = pd.DataFrame([
    {"status": "closed", "entry_date": "2026-11-05", "pnl_usd": -500, "risk_usd": 500},
    {"status": "closed", "entry_date": "2026-11-05", "pnl_usd": 250, "risk_usd": 500},
    {"status": "closed", "entry_date": "2026-11-06", "pnl_usd": 600, "risk_usd": 300},
    {"status": "open", "entry_date": "2026-11-06", "pnl_usd": None, "risk_usd": 300},
    {"status": "closed", "entry_date": "2026-11-09", "pnl_usd": 10, "risk_usd": 0},
])
b, bad = S.book_bundles(book)
check("묶음 2개: 11-05 = −0.25, 11-06 = 2.0 · Σ1R 0 묶음 1개는 뺌",
      list(b.index) == ["2026-11-05", "2026-11-06"] and near(b.iloc[0], -0.25) and near(b.iloc[1], 2.0) and bad == 1)
t = S.book_trades(book)
check("거래 1건 R: 청산 3건 (−1.0, 0.5, 2.0)", [round(v, 2) for v in t] == [-1.0, 0.5, 2.0])

# 5. 애널리스트 신호일: 점수 상위 5개 ex_10 평균 − 0.20, 채점 안 된 줄은 뺌
rows = [{"date": "2026-11-03", "dept": "a-v1", "ticker": f"T{i}", "score": 90 - i, "ex_10": float(i)} for i in range(7)]
rows.append({"date": "2026-11-03", "dept": "a-v1", "ticker": "NA", "score": 99, "ex_10": None})
rows += [{"date": "2026-11-04", "dept": "a-v1", "ticker": "X", "score": 50, "ex_10": 1.0},
         {"date": "2026-11-04", "dept": "b-v1", "ticker": "Y", "score": 50, "ex_10": -1.0}]
sc = pd.DataFrame(rows)
d = S.analyst_days(sc)
check("a-v1 11-03 = (0+1+2+3+4)/5 − 0.20 = 1.80 (미채점 99점 줄 제외, 6·7등 제외)", near(d["a-v1"]["2026-11-03"], 1.80))
check("a-v1 11-04 = 1.0 − 0.20 (5개 미만이면 있는 만큼) · b-v1 따로", near(d["a-v1"]["2026-11-04"], 0.80) and near(d["b-v1"]["2026-11-04"], -1.20))
check("추천 1건 기록: a-v1 8건 (채점된 것만)", len(S.analyst_picks(sc)["a-v1"]) == 8)

# 6. PBO — 한 변형이 모든 구간에서 1등이면 0, 앞 절반 1등이 뒤 절반 꼴찌면 1
days = [f"d{i:02d}" for i in range(40)]
wig = np.tile([0.001, -0.001], 20)
steady = pd.DataFrame({"A": 0.010 + wig, "B": 0.002 + wig, "C": 0.000 + wig, "D": -0.004 + wig}, index=days)
r = S.pbo(steady)
check("늘 1등인 변형 → PBO 0.00, 조합 70개, 40일 전부 씀", r["pbo"] == 0.0 and r["combos"] == 70 and r["days_used"] == 40 and r["dropped"] == 0)
check("변형 4개 → '참고 (변형 수 적어 순위가 거칠다)'", r["note"] == S.NOTE_FEW_VARIANTS)
# 손으로 센 값: A 는 앞 4조각 +1%·뒤 4조각 −2%, B 는 정반대. 안쪽에 앞 조각이 k개 들어간 조합 수 = C(4,k)²
#   k=3·4 → 안 1등 A, 밖에서는 꼴찌 / k=0·1 → 안 1등 B, 밖에서는 꼴찌 → 과최적화 쪽 1+16+16+1 = 34개
#   k=2 (36개) → 안팎 모두 B 가 1등 → 아님. PBO = 34/70
flip = pd.DataFrame({"A": np.r_[np.full(20, 0.01), np.full(20, -0.02)] + wig,
                     "B": np.r_[np.full(20, -0.01), np.full(20, 0.02)] + wig}, index=days)
r = S.pbo_core(flip)
check("앞 절반 1등 ↔ 뒤 절반 꼴찌 → PBO 34/70 (손으로 센 값)", abs(r["pbo"] - 34 / 70) < 1e-12)
# 순위 규칙: 변형 4개 중 밖에서 3등(아래에서 2번째)이면 ω = 2/5 → λ < 0 → 그 조합은 '과최적화' 쪽
#   A 는 안쪽(앞 4조각)에서만 1등, 나머지에서는 아래에서 2번째. 조합 {0,1,2,3} 하나만 따로 확인하기 어려우니 전체 비율의 범위만 본다
mixed = steady.copy()
mixed.loc[days[20:], "A"] = -0.002 + wig[20:]
r = S.pbo_core(mixed)
check("앞에서만 1등인 변형이 섞이면 PBO 가 0 과 1 사이", 0.0 < r["pbo"] < 1.0)
r = S.pbo(steady.iloc[:39])
check("39일 → '계산 불가 (거래일 39일 < 40일)'", r["pbo"] is None and r["note"] == "계산 불가 (거래일 39일 < 40일)")
r = S.pbo(steady[["A", "B", "C"]])
check("변형 3개 → 계산 불가", r["pbo"] is None and "변형 3개 < 4개" in r["note"])
long = pd.concat([steady, steady.iloc[:3].set_axis(["e0", "e1", "e2"])])
r = S.pbo(long)
check("43일 → 가장 오래된 3일 버리고 40일 사용", r["days_used"] == 40 and r["dropped"] == 3)
check("일별 자료 없음 → '계산 불가 (일별 자료 없음)'", S.pbo(None)["note"] == S.NA_NO_DAILY)
eq = pd.DataFrame([{"date": dd, "book": bk, "equity": e} for dd, e0 in [("2026-11-05", 100.0), ("2026-11-06", 110.0), ("2026-11-09", 99.0)]
                   for bk, e in [("V0", e0), ("V1", e0 * 2)]])
br = S.books_returns(eq)
check("일별 수익률 = 자산 전일 대비 (첫날 제외): +10%, −10%", len(br) == 2 and near(br["V0"].iloc[0], 0.10) and near(br["V1"].iloc[1], -0.10))

# 7. 실제 저장소 파일로 표를 만들어도 장부·연구 자료가 안 바뀐다 + 결론 문구 없음
SRC = ["ledger/shadow_book.csv", "ledger/agent_scores.csv", "data/research/books_daily.csv"]
h = lambda: [hashlib.sha256((REPO / p).read_bytes()).hexdigest() for p in SRC]  # noqa: E731
before = h()
text = S.build(REPO, "test", "test")
check("표 만들기 전후 장부·연구 자료 해시 같음 (읽기 전용)", before == h())
check("표에 MinTRL·PBO 두 절이 있고 섀도 장부 묶음 줄이 있다", "## 1. MinTRL" in text and "## 2. PBO" in text and "| 섀도 장부 | **진입 묶음** (주) |" in text)
check("결론 문구 없음 (통과·충족·개선·증명됨 같은 말을 쓰지 않음)", not any(w in text for w in ["통과", "충족", "개선 후보", "증명됨", "우수"]))

print()
print("실패 %d건" % len(fails) if fails else "전부 통과")
sys.exit(1 if fails else 0)
