"""진화 엔진 연구용 1판 시험 — 가짜 자료만 쓴다 (인터넷·실제 장부·AI 호출 없음).
사용법: python3 tests/research_evolution_test.py   (실패하면 종료 코드 1)
"""
import math
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research" / "evolution"))
import engine as E  # noqa: E402
import run as RUN  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


def stats(n, m, mean_R, lo, hi, select=-1.0, mdd=1.0, spy_mdd=1.0):
    return {"n": n, "m": m, "mean_R": mean_R, "ci_lo": lo, "ci_hi": hi, "select": select, "mdd": mdd, "spy_mdd": spy_mdd}


# ── 1. 판정 규칙 (기준 5절) ──
reg_ok_neg = {"위": stats(30, 10, -0.3, -0.6, -0.1), "아래": stats(30, 10, -0.4, -0.7, -0.1)}
check("표본 미달 → 판단 보류", E.verdict(stats(59, 30, -1, -2, -0.5), reg_ok_neg)[0] == "판단 보류")
check("신호일 미달 → 판단 보류", E.verdict(stats(100, 19, -1, -2, -0.5), reg_ok_neg)[0] == "판단 보류")
check("모든 조건 → 도태 후보", E.verdict(stats(60, 20, -0.4, -0.8, -0.1), reg_ok_neg)[0] == "도태 후보")
check("선별력 양수면 도태 아님 (시장 탓)", E.verdict(stats(60, 20, -0.4, -0.8, -0.1, select=0.5), reg_ok_neg)[0] != "도태 후보")
one = {"위": stats(10, 3, 0.1, -1, 1), "아래": stats(40, 12, -0.5, -0.9, -0.2)}
check("한 국면만 표본 → 도태 아님, 국면 약점", E.verdict(stats(60, 20, -0.4, -0.8, -0.1), one)[0] == "국면 약점")
mixed = {"위": stats(30, 10, 0.2, -0.1, 0.5), "아래": stats(30, 10, -0.9, -1.2, -0.5)}
check("한 국면 양수면 도태 아님", E.verdict(stats(60, 20, -0.4, -0.8, -0.1), mixed)[0] == "유지")
check("구간 상한 ≥ 0 이면 도태 아님", E.verdict(stats(60, 20, -0.4, -0.8, 0.01), reg_ok_neg)[0] == "유지")
check("MDD > SPY×2.5 → 도태 후보", E.verdict(stats(60, 20, 0.5, 0.1, 0.9, mdd=10.0, spy_mdd=3.9), {})[0] == "도태 후보")
check("구간 하한 > 0 → 상위 확실", E.verdict(stats(60, 20, 0.5, 0.1, 0.9), {})[0] == "상위 확실")
check("결론 문구 5종만", all(E.verdict(s, r)[0] in E.LABELS for s, r in [
    (stats(1, 1, 0, 0, 0), {}), (stats(60, 20, 0, -1, 1), {})]))

# ── 2. 부트스트랩 재현성·날짜 단위 ──
rng = np.random.default_rng(1)
df = pd.DataFrame({"date": np.repeat([f"2026-09-{d:02d}" for d in range(1, 26)], 3), "R": rng.normal(0.3, 1, 75)})
a, b = E.block_ci(df, "R"), E.block_ci(df, "R")
check("부트스트랩 같은 씨앗 → 같은 구간", a == b)
check("구간이 평균을 감쌈", a[0] < df["R"].mean() < a[1])
same = pd.DataFrame({"date": ["d1"] * 5, "R": [1.0] * 5})
check("신호일 1개면 구간 폭 0 (날짜 단위로 다시 뽑음)", E.block_ci(same, "R") == (1.0, 1.0))

# ── 3. MDD ──
check("MDD 계산", abs(E.mdd(pd.Series([10.0, -50.0, 20.0])) - 50.0) < 1e-9)

# ── 4. 변이: 한 요소만 ──
P = "너는 모멘텀형이다. 보유 기간은 3~30거래일.\n회피\n- atr_pct > 6% (손절폭)\n"
m2 = E.mutate_text(P, "M2")
check("M2 보유 기간만 바뀜", m2 and "5~15거래일" in m2[0] and "atr_pct > 6%" in m2[0] and "3~30" not in m2[0])
m3 = E.mutate_text(P, "M3")
check("M3 손절 폭 6→4, 보유 기간 그대로", m3 and "atr_pct > 4%" in m3[0] and "3~30거래일" in m3[0])
check("M3 기준 없으면 줄 추가", "atr_pct > 4%" in E.mutate_text("가치형", "M3")[0])
check("M2 보유 기간 없으면 건너뜀", E.mutate_text("가치형", "M2") is None)
for code in ("M1", "M4"):
    t = E.mutate_text(P, code)[0]
    check(f"{code} 원문 보존 + 한 줄 추가", t.startswith(P.rstrip()) and len(t.splitlines()) == len(P.rstrip().splitlines()) + 2)

# ── 5. 과최적화 경고 ──
base = {"n": 30, "mean_R": 0.4}
check("이후 표본 부족이면 판정 안 함", E.overfit_flag(base, {"n": 5, "mean_R": -1})[:4] == "이후 기간"[:4])
check("기준 + 이후 − → 의심", E.overfit_flag(base, {"n": 25, "mean_R": -0.1}).startswith("과최적화 의심"))
check("부모보다 0.5R 넘게 나쁨 → 의심",
      E.overfit_flag(base, {"n": 25, "mean_R": 0.1}, {"n": 25, "mean_R": 0.7}).startswith("과최적화 의심"))
check("정상", E.overfit_flag(base, {"n": 25, "mean_R": 0.3}, {"n": 25, "mean_R": 0.4}) == "이상 없음")

# ── 6. 비용 상한 ──
u = pd.DataFrame({"timestamp_utc": [f"2026-11-{d:02d} 11:00" for d in range(1, 11) for _ in range(4)],
                  "job": ["analyst:x"] * 40})
check("기존 호출 중앙값 4 → 주 4회", E.baseline_calls(u) == 4 and E.weekly_call_cap(4) == 4)

# ── 7. 현금 한도 장부: 현금이 음수가 되지 않음 ──
dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-09-01", periods=20)]
ents = [(d, f"T{i}") for d in dates for i in range(8)]   # 하루 8건 × 10% → 금방 현금 부족
out = pd.DataFrame([{"date": d, "ticker": t, "ret_10": -5.0, "ex_10": 1.0} for d, t in ents]).set_index(["date", "ticker"])
r = E.simulate(ents, out)
check("현금 최저 ≥ 0", r["cash_min"] >= -1e-6)
check("현금 부족이면 수량 축소 기록", r["shrunk"] > 0)
check("손실 장부 총수익 음수", r["ret_pct"] < 0)
check("거래 60건 미만·20일 미만이면 판단 보류", E.simulate(ents[:10], out)["verdict"] == "판단 보류")

# ── 8. 끝까지: 가짜 저장소로 run.py (등록부·장부를 바꾸지 않음) ──
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for sub in ("desk/agents", "desk/features", "ledger", "agents"):
        (root / sub).mkdir(parents=True)
    tick = [f"K{i}" for i in range(12)]
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-09-01", periods=30)]
    rng = np.random.default_rng(7)
    ag, sc, gl = [], [], []
    for i, d in enumerate(days):
        pd.DataFrame({"ticker": tick, "atr_pct": 2.0, "sector": ["Tech"] * 6 + ["Energy"] * 6}).to_csv(
            root / f"desk/features/{d}.csv", index=False)
        rows = [{"date": d, "dept": dept, "status": "incumbent", "ticker": t, "score": 60, "reason": "x"}
                for dept in ("good-v1", "bad-v1") for t in rng.choice(tick, 3, replace=False)]
        pd.DataFrame(rows).to_csv(root / f"desk/agents/{d}.csv", index=False)
        ag += rows
        for t in tick:
            ex = 2.0 if t in {x["ticker"] for x in rows if x["dept"] == "good-v1"} else -1.0
            sc.append({"date": d, "dept": "swing-lab", "ticker": t, "score": 1, "ret_5": 0, "ex_5": 0,
                       "ret_10": ex - 1, "ex_10": ex if i < 25 else None, "ret_20": None, "ex_20": None})
        gl.append({"signal_date": d, "risk_scale": 1.0 if i < 15 else 0.5})
    pd.DataFrame(sc).to_csv(root / "ledger/scores.csv", index=False)
    pd.DataFrame(gl).to_csv(root / "ledger/gate_log.csv", index=False)
    (root / "agents/good-v1.md").write_text("너는 시험용이다. 보유 기간은 3~30거래일.\n", encoding="utf-8")
    (root / "agents/registry.json").write_text('{"agents": []}', encoding="utf-8")
    before = (root / "agents/registry.json").read_bytes()
    RUN.main(["--root", str(root)])
    md = (root / "docs/research/진화엔진_리그.md").read_text(encoding="utf-8")
    check("리그 문서 생성", "## 1. 리그" in md and "good-v1" in md)
    idx = (root / "data/research/evolution/mutants/index.json")
    check("상위 애널리스트(good-v1) 변이 4개 생성", idx.exists() and pd.read_json(idx)["parent"].eq("good-v1").sum() == 4)
    j = (root / "docs/research/진화일지_엔진.md").read_text(encoding="utf-8")
    check("진화일지에 변이마다 한 줄", j.count("| good-v1-m") == 4)
    RUN.main(["--root", str(root)])
    check("다시 돌려도 같은 변이 다시 안 만듦", pd.read_json(idx).shape[0] == 4)
    check("등록부 안 바뀜", (root / "agents/registry.json").read_bytes() == before)
    check("agents/ 에 새 파일 없음", sorted(p.name for p in (root / "agents").iterdir()) == ["good-v1.md", "registry.json"])
    picks, watch = E.build_records(E.load(root))
    check("관망 기록 생성·관망 적중 = ex ≤ 0", len(watch) > 0 and watch["hit"].eq((watch["ex"] <= 0).astype(float)).all())
    check("국면 매핑 (1.0 위 / 0.5 아래)", set(picks["regime"]) == {"위", "아래"})
    lg = {r["dept"]: r for r in E.league(picks, watch)}
    check("좋은 애널리스트 선별력 > 나쁜 애널리스트", lg["good-v1"]["select"] > lg["bad-v1"]["select"])
    check("모두 NaN 없는 n", all(isinstance(r["n"], int) for r in lg.values()))

print(f"\n실패 {len(fails)}건" if fails else "\n전부 통과")
sys.exit(1 if fails else 0)
