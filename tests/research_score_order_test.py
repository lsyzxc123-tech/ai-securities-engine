"""R-021-1 점수 순서 비교 시험 — 가짜 장부만 쓴다 (인터넷·실제 장부·AI 호출 없음).
사용법: python3 tests/research_score_order_test.py   (실패하면 종료 코드 1)
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research"))
import score_order as SO  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


# 1) A: 경계 동점 비율 나눔 — 남은 자리 2, 동점 4개면 동점 평균 × 2
sc = np.array([5, 4, 4, 3, 3, 3, 3, 1], float)
ex = np.array([10, 6, 4, 1, 2, 3, 6, 100], float)
check("A 경계 동점 기대값", abs(SO.top_k_mean(sc, ex, 5) - (10 + 6 + 4 + 2 * 3.0) / 5) < 1e-12)
check("A 동점 없음", abs(SO.top_k_mean(np.arange(8.0), ex, 5) - ex[3:].mean()) < 1e-12)

# 2) C: 씨앗 0~999 고정 → 재현, 1,000개
r1, r2 = SO.random_means(ex, 5), SO.random_means(ex, 5)
check("C 1,000번·재현", len(r1) == 1000 and np.array_equal(r1, r2))
check("백분위: 최댓값보다 크면 100", SO.percentile_of(1e9, r1) == 100.0)


def fake(days, start="2026-12-01", n=8, good=True, dept="earnings-ai"):
    rows = []
    for i, t in enumerate(pd.bdate_range(start, periods=days)):
        for j in range(n):
            s = j + 1                       # 점수 1..n
            e = (s if good else -s) + (i % 3) * 0.1
            rows.append({"date": t.strftime("%Y-%m-%d"), "dept": dept, "ticker": f"T{j}", "score": s,
                         "ex_5": e, "ex_10": e})
    return pd.DataFrame(rows)


# 3) 판정 3가지
res = SO.analyze(fake(25, good=True))
o = res["groups"][0]["official"]
check("점수가 맞으면 '기준 충족'", o["verdict"] == "기준 충족" and o["days"] == 25 and o["picks"] == 125)
res = SO.analyze(fake(25, good=False))
o = res["groups"][0]["official"]
check("점수가 거꾸로면 '기준 미충족' + 0 아래 사실", o["verdict"] == "기준 미충족" and o["all_below_zero"] is True)
res = SO.analyze(fake(19, good=True))
check("신호일 19일 → '판단 보류'", res["groups"][0]["official"]["verdict"] == "판단 보류")
check("기록만 부서는 결론 문구 없음", all("verdict" not in g["official"] for g in res["groups"][1:]))

# 4) 공식/참고 나눔: 12-01 전은 참고
df = pd.concat([fake(10, start="2026-11-02"), fake(5, start="2026-12-01")])
g = SO.analyze(df)["groups"][0]
check("12-01 전은 참고", g["reference"]["days"] == 10 and g["official"]["days"] == 5)

# 5) 후보 6개 미만 날 빼기, 음수 점수 빼기, 채점 대기·시세 없음
df = fake(3, n=5)                                              # 5개뿐 → 3일 다 뺌
df = pd.concat([df, fake(1, start="2026-12-10", n=6)])
neg = fake(1, start="2026-12-10", n=1).assign(score=-2, ticker="NEG")   # 음수 1개 더해도 n=6 그대로
pend = fake(1, start="2026-12-11", n=8).assign(ex_10=np.nan)
nop = fake(1, start="2026-12-14", n=7)
nop.loc[nop.index[0], "ex_10"] = np.nan                       # 1줄 시세 없음 → 6개로 계속
g = SO.analyze(pd.concat([df, neg, pend, nop]))["groups"][0]
check("6개 미만 3일 뺌", g["skip"]["small_days"] == 3)
check("채점 대기 1일", g["skip"]["pending_days"] == 1)
check("시세 없음 1줄", g["skip"]["no_price_rows"] == 1)
check("음수 점수 뺀 날 n=6", [d["n"] for d in g["days"]] == [6, 6])

# 6) 블록 다시 뽑기: 씨앗 0 고정 재현, 10일 미만 N/A
d = np.linspace(-1, 2, 30)
check("구간 재현", SO.ci(d) == SO.ci(d))
check("9일 → 구간 N/A", SO.ci(d[:9]) == (None, None))

# 7) 명령 실행: 파일 쓰기 + 장부 안 바꿈
with tempfile.TemporaryDirectory() as tmp:
    src = Path(tmp) / "scores.csv"
    fake(22).to_csv(src, index=False)
    raw = src.read_bytes()
    md, js = Path(tmp) / "o.md", Path(tmp) / "o.json"
    p = subprocess.run([sys.executable, str(REPO / "scripts/research/score_order.py"), "--scores", str(src),
                        "--out-md", str(md), "--out-json", str(js)], capture_output=True, text=True)
    check("명령 성공", p.returncode == 0)
    check("결과 파일 생김", md.exists() and set(json.loads(js.read_text(encoding="utf-8"))) == {"R-021-1", "R-021-2"})
    check("장부 바이트 그대로", src.read_bytes() == raw)

# 8) R-021-2: 후보 3~5개 날 포함, k = min(5, n//2)
check("R-021-2 k 공식", [SO.STUDIES["R-021-2"][1](n) for n in (3, 4, 5, 6, 9, 10, 30)] == [1, 2, 2, 3, 4, 5, 5])
df = pd.concat([fake(3, start="2026-12-01", n=3), fake(2, start="2026-12-04", n=5), fake(1, start="2026-12-08", n=2),
                fake(2, start="2026-12-09", n=8)])
g1 = SO.analyze(df, "R-021-1")["groups"][0]
g2 = SO.analyze(df, "R-021-2")["groups"][0]
check("R-021-1 은 그대로 (n≥6 만 2일, k=5)", [d["k"] for d in g1["days"]] == [5, 5] and g1["skip"]["small_days"] == 6)
check("R-021-2 는 n≥3 7일, k=1·2·4", [d["k"] for d in g2["days"]] == [1, 1, 1, 2, 2, 4, 4] and g2["skip"]["small_days"] == 1)
check("R-021-2 n=3 → A = 최고 점수 1개", abs(g2["days"][0]["A"] - df[df.date == "2026-12-01"].ex_10.max()) < 1e-9)
check("R-021-2 대조: n≥6 날만 2일", g2["skip"]["official_n6_only"]["days"] == 2)
check("R-021-2 60건 미만이면 판단 보류", g2["official"]["verdict"] == "판단 보류")
res = SO.analyze(fake(30, n=4), "R-021-2")["groups"][0]["official"]      # 30일 × 2건 = 60건
check("R-021-2 30일·60건, 점수 맞음 → 기준 충족", res["picks"] == 60 and res["verdict"] == "기준 충족")
res = SO.analyze(fake(29, n=4), "R-021-2")["groups"][0]["official"]      # 58건
check("R-021-2 58건 → 판단 보류 (60건 기준 그대로)", res["verdict"] == "판단 보류")

src_txt = (REPO / "scripts/research/score_order.py").read_text(encoding="utf-8")
check("AI 호출·게이트 import 없음", "anthropic" not in src_txt and "import llm" not in src_txt and "import gate" not in src_txt)

print(f"\n{'❌ 실패 ' + str(len(fails)) + '건' if fails else '✅ 전부 통과'}")
sys.exit(1 if fails else 0)
