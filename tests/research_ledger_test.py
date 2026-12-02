"""의사결정 원장 + 메타라벨 시험 — 가짜 자료만 (인터넷·실제 장부·AI 호출 없음).
사용법: python3 tests/research_ledger_test.py   (실패하면 종료 코드 1)
"""
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research" / "ledger"))
import build as B  # noqa: E402
import meta as M  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


# ── 가짜 저장소 ──
tmp = Path(tempfile.mkdtemp())
for d in ("data/research/timemachine", "desk/features", "desk/agents", "desk/candidates", "ledger"):
    (tmp / d).mkdir(parents=True)
pred = [{"id": "2026-11-04-AAA", "signal_date": "2026-11-04", "ticker": "AAA", "group": "승인", "depts": "swing-lab",
         "p_target_first": 0.2, "p_stop_first": 0.4, "ev_R": 0.1},
        {"id": "2026-11-04-BBB", "signal_date": "2026-11-04", "ticker": "BBB", "group": "거절", "depts": "chart-rules, swing-lab",
         "fails": "변동성 과다", "p_target_first": 0.1, "p_stop_first": 0.5, "ev_R": -0.2},
        {"id": "2026-11-04-CCC", "signal_date": "2026-11-04", "ticker": "CCC", "group": "관망", "depts": "chart-rules",
         "p_target_first": 0.3, "p_stop_first": 0.3, "ev_R": 0.3}]
(tmp / "data/research/timemachine/predictions.jsonl").write_text("\n".join(json.dumps(x) for x in pred), encoding="utf-8")
sc = [{"id": "2026-11-04-AAA", "kind": "target", "R": 2.0, "mae_r": -0.3, "mfe_r": 2.0, "exit_date": "2026-11-10", "src": "research:V0"},
      {"id": "2026-11-04-CCC", "kind": "stop", "R": -1.0, "mae_r": -1.0, "mfe_r": 0.2, "exit_date": "2026-11-05", "src": "virtual"}]
(tmp / "data/research/timemachine/scored.jsonl").write_text("\n".join(json.dumps(x) for x in sc), encoding="utf-8")
pd.DataFrame([{"signal_date": "2026-11-04", "ticker": "AAA", "composite": 0.6, "depts": "swing-lab", "decision": "통과",
               "fails": "", "warns": "", "risk_scale": 1.0, "rr": 2.0},
              {"signal_date": "2026-11-04", "ticker": "BBB", "composite": 0.5, "depts": "swing-lab", "decision": "거절",
               "fails": "변동성 과다", "warns": "", "risk_scale": 1.0, "rr": 2.0},
              {"signal_date": "2026-11-05", "ticker": "DDD", "composite": 0.5, "depts": "swing-lab", "decision": "통과",
               "fails": "", "warns": "", "risk_scale": 0.5, "rr": 2.0}]).to_csv(tmp / "ledger/gate_log.csv", index=False)
pd.DataFrame([{"ticker": "AAA", "rsi14": 55.0, "ret_5": 1.0, "atr_pct": 2.0, "sector": "Tech"}]).to_csv(tmp / "desk/features/2026-11-04.csv", index=False)
pd.DataFrame([{"date": "2026-11-04", "dept": "value-v1", "ticker": "AAA", "score": 70.0}]).to_csv(tmp / "desk/agents/2026-11-04.csv", index=False)
pd.DataFrame([{"date": "2026-11-04", "dept": "swing-lab", "ticker": "AAA", "score": 22.0}]).to_csv(tmp / "desk/candidates/swing-lab.csv", index=False)
pd.DataFrame([{"book": "V0", "id": "2026-11-04-AAA", "status": "closed", "r": 1.8, "reason": "익절", "mae_pct": -1.0, "mfe_pct": 5.0,
               "mae_r": -0.3, "mfe_r": 2.0, "entry_date": "2026-11-05", "exit_date": "2026-11-10"},
              {"book": "REJ", "id": "2026-11-04-BBB", "status": "closed", "r": -1.0, "reason": "손절", "mae_pct": -4.0, "mfe_pct": 0.5,
               "mae_r": -1.0, "mfe_r": 0.1, "entry_date": "2026-11-05", "exit_date": "2026-11-06"}]).to_csv(tmp / "data/research/trades.csv", index=False)
pd.DataFrame([{"signal_date": "2026-11-04", "ticker": "AAA", "book": "V1", "decision": "거절"}]).to_csv(tmp / "data/research/decisions.csv", index=False)
pd.DataFrame([{"date": "2026-11-04", "dept": "analyst-desk", "ticker": "AAA", "score": 1, "ret_10": 3.0, "ex_10": 1.5}]).to_csv(tmp / "ledger/scores.csv", index=False)

pd.DataFrame([{"id": "2026-11-04-AAA", "bull_conf": 60, "bear_conf": 50, "net_conf": 10, "bear_key": "실적", "status": "완료",
               "cost_usd": 0.0006}]).to_csv(tmp / "ledger/debate.csv", index=False)
df = B.build(B.load(tmp), "2026-11-24")
r = df.set_index("id")
check("후보 4줄 (TM 3 + 게이트에만 있는 1), id 중복 없음", len(df) == 4 and not df["id"].duplicated().any())
check("결정: 승인→채택, 거절, 관망, 게이트 통과→채택",
      [r.at[i, "decision"] for i in ("2026-11-04-AAA", "2026-11-04-BBB", "2026-11-04-CCC", "2026-11-05-DDD")] == ["채택", "거절", "관망", "채택"])
check("진입 시점 특징값", r.at["2026-11-04-AAA", "f_rsi14"] == 55.0 and np.isnan(r.at["2026-11-04-CCC", "f_rsi14"]))
check("애널리스트 점수·최고 점수", r.at["2026-11-04-AAA", "a_value-v1"] == 70.0 and r.at["2026-11-04-AAA", "analyst_max"] == 70.0)
check("부서 후보 점수", r.at["2026-11-04-AAA", "c_swing-lab"] == 22.0)
check("부서 수", r.at["2026-11-04-BBB", "n_depts"] == 2)
check("규칙 통과 여부·실패 사유", bool(r.at["2026-11-04-AAA", "rule_pass"]) and r.at["2026-11-04-BBB", "fails"] == "변동성 과다")
check("TM 결과 R·MAE·MFE", r.at["2026-11-04-AAA", "out_R"] == 2.0 and r.at["2026-11-04-AAA", "out_mfe_r"] == 2.0)
check("보유일 (11-05 진입 → 11-10 청산 = 4영업일)", r.at["2026-11-04-AAA", "out_hold_days"] == 4)
check("결과 미확정 표시", not r.at["2026-11-04-BBB", "out_final"] and r.at["2026-11-04-AAA", "out_final"])
check("실제 장부 V0·거절 추적 REJ 결과", r.at["2026-11-04-AAA", "act_book"] == "V0" and r.at["2026-11-04-BBB", "act_book"] == "REJ")
check("대안 장부 V1 결정", r.at["2026-11-04-AAA", "book_V1"] == "거절")
check("공식 채점 ex_10", r.at["2026-11-04-AAA", "ex_10"] == 1.5)
check("토론 기록 칸 (있을 때만, 기록용)", r.at["2026-11-04-AAA", "debate_net_conf"] == 10 and np.isnan(r.at["2026-11-04-BBB", "debate_net_conf"]))

# ── 로지스틱 회귀 ──
rng = np.random.default_rng(0)
n = 400
X = pd.DataFrame({c: rng.normal(size=n) for c in M.FEATURES})
y = (rng.random(n) < 1 / (1 + np.exp(-(1.5 * X["tm_ev_R"] - 1.0)))).astype(float)
m = M.Logit().fit(X, y)
p = m.predict(X)
check("로지스틱: 진짜 신호 방향 학습 (AUC > 0.7)", M.auc(y, p) > 0.7)
check("결측값도 예측 (중앙값 채움)", np.isfinite(m.predict(X.assign(tm_ev_R=np.nan))).all())
check("기저율", abs(m.base - y.mean()) < 1e-12)
check("AUC 완벽 = 1, 반대 = 0", M.auc(np.array([0, 1.0]), np.array([0.1, 0.9])) == 1.0 and M.auc(np.array([0, 1.0]), np.array([0.9, 0.1])) == 0.0)

# ── Purged K-fold ──
days = pd.bdate_range("2026-07-01", periods=60).strftime("%Y-%m-%d")
d = pd.DataFrame({"signal_date": np.repeat(days, 5)})
d["exit"] = [str(np.busday_offset(s, 10, roll="forward")) for s in d["signal_date"]]
ok = True
for tr, te in M.purged_folds(d):
    t0, t1 = d.iloc[te]["signal_date"].min(), d.iloc[te]["exit"].max()
    a = d.iloc[tr]
    ok &= not ((a["signal_date"] <= t1) & (a["exit"] >= t0)).any()
    ok &= not ((a["signal_date"] > d.iloc[te]["signal_date"].max())
               & (a["signal_date"] <= str(np.busday_offset(d.iloc[te]["signal_date"].max(), 10, roll="forward")))).any()
    ok &= len(set(tr) & set(te)) == 0
check("purge: 학습 줄의 [신호일, 청산일] 이 시험 구간과 겹치지 않음 + 시험 뒤 10영업일 엠바고", ok)
check("fold 5개", len(M.purged_folds(d)) == 5)

# ── 섀도: 그날 이전에 확정된 결과만으로 학습 ──
n = 300
days = pd.bdate_range("2026-07-01", periods=60).strftime("%Y-%m-%d")
sd = pd.DataFrame({c: rng.normal(size=n) for c in M.FEATURES})
sd["signal_date"] = np.repeat(days, 5)
sd["id"] = [f"x{i}" for i in range(n)]
sd["ticker"] = "T"
sd["decision"] = "채택"
sd["out_final"] = True
sd["out_R"] = np.where(rng.random(n) < 0.3, 2.0, -1.0)
sd["out_exit_date"] = [str(np.busday_offset(s, 10, roll="forward")) for s in sd["signal_date"]]
sh = M.shadow(sd, set(), "t")
D = sh.dropna(subset=["p"])["signal_date"].min()
lab = M.labeled(sd)
check("섀도: 학습 수 = 그날 이전 청산된 확정 결과 수", (sh[sh["signal_date"] == D]["train_n"] == (lab["exit"] < D).sum()).all())
check("섀도: 학습 최소치 전 날짜는 예측 없음", sh[sh["signal_date"] < D]["p"].isna().all() and (sh[sh["signal_date"] < D]["train_n"] < M.MIN_TRAIN).all())
fut = sd.copy()
fut.loc[fut["signal_date"] > D, "out_R"] = 2.0          # 미래 결과를 바꿔도 D 의 예측은 그대로여야 함
sh2 = M.shadow(fut, set(), "t")
check("섀도: 미래 결과가 바뀌어도 그날 예측 불변 (누수 없음)",
      np.allclose(sh[sh["signal_date"] == D]["p"].to_numpy(float), sh2[sh2["signal_date"] == D]["p"].to_numpy(float)))
check("섀도: 처리한 후보는 다시 계산 안 함", len(M.shadow(sd, set(sd["id"]), "t")) == 0)
late = M.shadow(sd, set(sd["id"][1:]), "t")
check("섀도: 늦게 들어온 후보만 새로 기록", len(late) == 1 and late["id"].iloc[0] == "x0")
check("섀도: 채택 후보는 메타 채택/거절 표시", sh.dropna(subset=["p"])["meta_take"].notna().all())
c = M.compare(sh, sd, True, 0.1)
check("공식 구간(11-25~) 표본 없음 → 판단 보류", c["verdict"].startswith("판단 보류"))
c = M.compare(sh, sd, False, 0.1)
check("참고 구간 문구", c["verdict"].startswith("참고"))
lo, hi = M.block_ci(pd.Series(rng.normal(0.5, 0.1, 40)))
check("블록 다시 뽑기 구간", 0.4 < lo < 0.5 < hi < 0.6)

print(f"\n실패 {len(fails)}건" if fails else "\n전부 통과")
sys.exit(1 if fails else 0)
