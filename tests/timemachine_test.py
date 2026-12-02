"""일봉 Time Machine 시험 — 고정 가짜 시세 + 고정 seed. 인터넷·실제 장부·부서 저장소는 쓰지 않는다 (AI 호출 없음, 비용 $0).

확인하는 것: 재현성(같은 seed = 같은 결과), 미래 참조 방지(신호일 뒤 일봉·실적일 미사용), drift 0 버전, 기준선 비교, 같은 날 손절·목표 동시 터치(손절 우선), 갭 손절(시가 체결), 실적 플래그 경계,
실적 봉 분리, 표본 부족 N/A, 게이트 실제 코드(update_book)와 같은 체결 결과, 과거 셋업 재실행, 관망 판정, 채점(Brier), 요약·카드.
사용법: python3 tests/timemachine_test.py   (실패하면 종료 코드 1)
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research"))
import timemachine as TM  # noqa: E402
import tm_report as TR  # noqa: E402
import tm_run as RUN  # noqa: E402
import tm_setups as TS  # noqa: E402

G = TM.G
RULES = yaml.safe_load((REPO / "firm" / "gate_rules.yaml").read_text(encoding="utf-8"))
HOLD = 10
PP0 = {"slip": 0.0, "stop_atr": 1.5, "rr": 2.0, "holding": HOLD}   # 비용 없는 플랜 (손으로 계산하기 쉬움)
fails = []


def check(name, ok, msg=""):
    print(("통과" if ok else "실패"), name, msg if not ok else "")
    if not ok:
        fails.append(name)


def fake(n=420, seed=1, start="2025-03-03", vol=0.02, px0=100.0) -> pd.DataFrame:
    """고정 seed 가짜 일봉."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=n)
    c = px0 * np.exp(np.cumsum(rng.normal(0.0004, vol, n)))
    o = np.concatenate([[px0], c[:-1]]) * (1 + rng.normal(0, vol / 4, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, vol / 2, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, vol / 2, n)))
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": 5e6}, index=idx)


def path(*bars):
    """ATR 단위 봉 (g,h,l,c) 목록 → 경로 1개."""
    return np.array([bars], dtype=float)


# ── 1. ATR: 게이트와 같은 값 ──
df = fake()
check("ATR 이 게이트 G.atr 와 같다", abs(TM.atr_series(df).iloc[-1] - G.atr(df)) < 1e-12)

# ── 2. 체결 계산기 경계 케이스 (진입 시가 = 0, 손절 −1.5, 목표 +3.0) ──
r = TM.simulate(path((0, 3.2, -1.6, 1.0)), 50, 0, 1.5, 2.0, HOLD)
check("같은 날 손절·목표 동시 터치 → 손절 우선", r["kind"][0] == 2 and abs(r["R"][0] + 1.0) < 1e-9, f"{r['kind']} {r['R']}")
r = TM.simulate(path((0, 0.5, -0.5, 0.0), (-3.0, -2.5, -3.5, -3.0)), 50, 0, 1.5, 2.0, HOLD)
check("갭 손절: 둘째 날 시가가 손절가 아래 → 시가 체결 (R = −2)", r["kind"][0] == 2 and abs(r["R"][0] + 2.0) < 1e-9 and r["exit_k"][0] == 1, f"{r['R']}")
check("갭 손절: MAE 는 체결가까지만 (−2R)", abs(r["mae_r"][0] + 2.0) < 1e-9, f"{r['mae_r']}")
r = TM.simulate(path((-3.0, -2.0, -3.5, -2.5)), 50, 0, 1.5, 2.0, HOLD)
check("첫날 갭은 진입가 자체 (시가 진입) → 손절가도 같이 내려감", r["stop"][0] == -4.5 and not r["done"][0])
r = TM.simulate(path((0, 0.5, -0.5, 0.0), (4.0, 4.5, 3.8, 4.2)), 50, 0, 1.5, 2.0, HOLD)
check("갭 목표: 시가가 목표가 위 → 시가 체결 (R = 4/1.5)", r["kind"][0] == 1 and abs(r["R"][0] - 4 / 1.5) < 1e-9, f"{r['R']}")
r = TM.simulate(np.array([[(0, 0.2, -0.2, 0.1)] * HOLD], dtype=float), 50, 0, 1.5, 2.0, HOLD)
check("둘 다 안 닿으면 보유 마지막 날 종가 청산 (미도달)", r["kind"][0] == 0 and r["exit_k"][0] == HOLD - 1 and abs(r["R"][0] - 1.0 / 1.5) < 1e-9, f"{r['R']}")
r = TM.simulate(np.array([[(0, 0.2, -0.2, 0.1)] * 4], dtype=float), 50, 0, 1.5, 2.0, HOLD)
check("일봉이 모자라면 '진행 중' (끝난 것으로 치지 않음)", not r["done"][0])
r = TM.simulate(path((0, 3.5, -0.1, 3.2)), 50, 0.001, 1.5, 2.0, HOLD)
check("비용: 매수는 비싸게·청산은 싸게 → 목표 도달 R 이 2 보다 조금 작다", r["kind"][0] == 1 and 1.9 < r["R"][0] < 2.0, f"{r['R']}")

# ── 3. 게이트 실제 코드(update_book)와 같은 결과 ──
rules_cost = RULES | {"costs": {"slippage_bps": 10, "start_date": "2020-01-01"}}
same, n_cmp = True, 0
for seed in range(1, 13):
    d = fake(120, seed=seed, vol=0.03)
    sig = d.index[80]
    book = pd.DataFrame([{c: None for c in G.BOOK_COLS} | {"id": "x", "ticker": "T", "signal_date": sig.strftime("%Y-%m-%d"), "status": "pending", "risk_scale": 1.0}],
                        columns=G.BOOK_COLS).astype(object)
    book = G.update_book(book, {"T": d, "SPY": d}, rules_cost, HOLD)
    b = book.iloc[0]
    mine = TM.replay(d, sig, TM.plan_params(rules_cost, HOLD, sig + pd.Timedelta(days=1)))
    if b["status"] != "closed" or mine["status"] != "done":
        same = False
        break
    n_cmp += 1
    kind = {"손절": "stop", "익절": "target", "보유기간 만료": "neither"}[b["exit_reason"]]
    if kind != mine["kind"] or abs(float(b["r_multiple"]) - mine["R"]) > 0.011 or b["exit_date"] != mine["exit_date"] or abs(float(b["entry"]) - mine["entry"]) > 1e-3:
        same = False
        print("  차이:", seed, b["exit_reason"], b["r_multiple"], b["exit_date"], mine)
        break
check(f"게이트 update_book 과 같은 청산 사유·R·날짜 ({n_cmp}건, 비용 포함)", same and n_cmp == 12)

# ── 4. 몬테카를로: 재현성 ──
sig = df.index[-21]
pp = TM.plan_params(RULES, HOLD, sig + pd.Timedelta(days=1))
a = TM.monte_carlo(df, sig, pp, TM.seed_for("2026-01-01-TEST"), n_paths=2000)
b = TM.monte_carlo(df, sig, pp, TM.seed_for("2026-01-01-TEST"), n_paths=2000)
c = TM.monte_carlo(df, sig, pp, TM.seed_for("2026-01-01-OTHER"), n_paths=2000)
check("같은 seed → 완전히 같은 결과", a == b and a["ex"] is not None)
check("다른 seed → 다른 결과", a["ex"] != c["ex"])
check("확률 합 = 1", abs(a["ex"]["p_target_first"] + a["ex"]["p_stop_first"] + a["ex"]["p_neither"] - 1) < 2e-4, str(a["ex"]))
check("seed 는 신호 id 로 고정", TM.seed_for("2026-11-04-AAA") == TM.seed_for("2026-11-04-AAA") != TM.seed_for("2026-11-04-MPC"))
check("신호일 뒤 일봉은 쓰지 않는다 (뒤를 잘라도 같은 결과)", TM.monte_carlo(df[df.index <= sig], sig, pp, TM.seed_for("2026-01-01-TEST"), n_paths=2000) == a)
check("실적일 자료가 없으면 분리 없이 계산하고 표시", a["main"] == "all_bars" and a["earnings_in_horizon"] is None and a["incl"] is None)

# 손으로 답을 아는 고정 표본: 매일 +0.4 씩 오르고 폭이 일정 → 어떤 블록을 뽑아도 5일째 목표 도달
idx = pd.bdate_range("2025-01-01", periods=300)
cl = 100 + 0.4 * np.arange(300)
flat = pd.DataFrame({"Open": cl - 0.4, "High": cl + 0.1, "Low": cl - 0.5, "Close": cl, "Volume": 1e6}, index=idx)
m = TM.monte_carlo(flat, idx[-1], PP0, 7, n_paths=500)
check("고정 표본 정답: 목표 도달 100%, ev_R = +2.00", m["ex"]["p_target_first"] == 1.0 and abs(m["ex"]["ev_R"] - 2.0) < 1e-6 and m["ex"]["p_stop_first"] == 0.0, str(m["ex"]))
check("고정 표본 정답: MFE 중앙값 = +2R (목표가까지만)", abs(m["ex"]["median_MFE_R"] - 2.0) < 1e-6, str(m["ex"]))

short = TM.monte_carlo(df.iloc[:200], df.index[199], pp, 1, n_paths=100)
check("표본 250일 미만 → N/A", short["ex"] is None and "표본 부족" in short["mc_note"])
check("신호일 일봉 없음 → N/A", TM.monte_carlo(df, df.index[-1] + pd.Timedelta(days=1), pp, 1, n_paths=100)["ex"] is None)

# ── 5. 실적 플래그 경계 ──
s0 = pd.Timestamp("2026-11-09")   # 월요일
B = pd.tseries.offsets.BDay
check("실적일 = 신호일 → 보유 구간 아님", TM.earnings_flag(s0, s0, HOLD) == (False, None))
check("실적일 = 신호 다음 거래일 → 해당 (위치 0)", TM.earnings_flag(s0, s0 + B(1), HOLD) == (True, 0))
check("실적일 = 신호일 + (보유일+1) 거래일 → 해당 (끝 경계 포함)", TM.earnings_flag(s0, s0 + B(HOLD + 1), HOLD) == (True, HOLD))
check("실적일 = 신호일 + (보유일+2) 거래일 → 아님", TM.earnings_flag(s0, s0 + B(HOLD + 2), HOLD) == (False, None))
check("실적일 모름 → N/A", TM.earnings_flag(s0, None, HOLD) == (None, None))
check("게이트 로그 2026-11-04 DIS (실적 11-17) → 해당", TM.earnings_flag("2026-11-04", "2026-11-17", HOLD)[0] is True)

# ── 6. 실적 봉 분리 ──
e_df = fake(420, seed=5)
e_dates = [e_df.index[i] for i in (60, 125, 190, 255, 320, 385)]
for d in e_dates:   # 실적 발표일에 큰 하락 갭을 심는다
    i = e_df.index.get_loc(d)
    e_df.iloc[i:, :4] *= 0.85
    e_df.iloc[i, e_df.columns.get_loc("High")] = e_df["Open"].iloc[i] * 1.001
sig_e = e_df.index[400]
pp_e = TM.plan_params(RULES, HOLD, sig_e + pd.Timedelta(days=1))
no_e = TM.monte_carlo(e_df, sig_e, pp_e, 11, earn_dates=e_dates, earnings_date=sig_e + B(30), n_paths=4000)
in_e = TM.monte_carlo(e_df, sig_e, pp_e, 11, earn_dates=e_dates, earnings_date=sig_e + B(3), n_paths=4000)
all_b = TM.monte_carlo(e_df, sig_e, pp_e, 11, n_paths=4000)
check("실적 봉(발표일+다음날)을 표본에서 뺀다", no_e["earn_bars_removed"] == 8 and no_e["sample_n"] == 242 and no_e["earn_sample_n"] == 6, str({k: no_e[k] for k in ("earn_bars_removed", "sample_n", "earn_sample_n")}))
check("보유 구간에 실적 없음 → 제외 버전만, 플래그 false", no_e["earnings_in_horizon"] is False and no_e["incl"] is None and no_e["main"] == "ex_earnings")
check("보유 구간에 실적 있음 → 플래그 true, 두 버전 모두 기록", in_e["earnings_in_horizon"] is True and in_e["ex"] is not None and in_e["incl"] is not None and in_e["main"] == "incl_earnings")
check("제외 버전은 실적 유무와 무관하게 같다 (같은 seed)", in_e["ex"] == no_e["ex"])
check("실적 포함 버전은 손절 확률이 더 높다 (심어 둔 하락 갭)", in_e["incl"]["p_stop_first"] > in_e["ex"]["p_stop_first"] + 0.05, f"{in_e['incl']} vs {in_e['ex']}")
check("분리 안 한 표본은 제외 버전과 다르다", all_b["ex"] != no_e["ex"])
few = TM.monte_carlo(e_df, sig_e, pp_e, 11, earn_dates=e_dates[-2:], earnings_date=sig_e + B(3), n_paths=500)
check("과거 실적 반응 봉 4개 미만 → 포함 버전 N/A", few["incl"] is None and few["main"] == "ex_earnings" and "N/A" in few["mc_note"])

# ── 7. 예측 줄 (요구 필드) ──
sigd = {"id": "2026-01-01-TEST", "signal_date": sig.strftime("%Y-%m-%d"), "ticker": "TEST", "group": "관망", "depts": "analyst-desk", "sector": None, "earnings": None, "fails": ""}
rec = TM.predict(sigd, df, RULES, HOLD, n_paths=1000)
need = ["p_target_first", "p_stop_first", "p_neither", "ev_R", "median_MAE_R", "median_MFE_R", "hist_n", "hist_win", "hist_loss", "avg_R_hist",
        "earnings_in_horizon", "low_sample", "seed", "data_asof"]
check("예측 줄에 요구 필드가 모두 있다", all(k in rec for k in need), str([k for k in need if k not in rec]))
check("과거 셋업 N/A 면 hist·low_sample 은 null", rec["hist_n"] is None and rec["low_sample"] is None)
check("관망에도 계획 진입·손절·목표 값이 있다", rec["entry_plan"] and rec["stop_plan"] < rec["entry_plan"] < rec["target_plan"])
check("data_asof = 신호일", rec["data_asof"] == sigd["signal_date"])

# ── 8. 과거 셋업 재실행 ──
h_df = fake(900, seed=3, start="2023-01-02")
h_sig = h_df.index[-1]
mask = pd.DataFrame(False, index=h_df.index, columns=["AAA", "BBB"])
mask.iloc[[300, 301, 302, 500, 700, 895], 0] = True     # 301·302 는 300 보유 중 재발동 → 제외, 895 는 신호일 전에 안 끝남 → 제외
mask.iloc[[10, 400], 1] = True                           # 10 은 3년보다 오래됨 → 제외
hr = TM.hist_replay(mask, {"AAA": h_df, "BBB": fake(900, seed=4, start="2023-01-02")}, h_sig, PP0, "AAA")
check("과거 셋업: 겹치는 재발동·미완료·3년 밖 제외", hr["hist_n"] == 4 and hr["hist_n_self"] == 3 and hr["hist_n_sector"] == 1, str(hr))
check("과거 셋업: 승+패+미도달 = n, 20건 미만이면 low_sample", hr["hist_win"] + hr["hist_loss"] + hr["hist_neither"] == hr["hist_n"] and hr["low_sample"] is True)
empty = TM.hist_replay(mask & False, {"AAA": h_df}, h_sig, PP0, "AAA")
check("과거 셋업: 발동 0건 → 평균 R N/A", empty["hist_n"] == 0 and empty["avg_R_hist"] is None and empty["low_sample"] is True)

# ── 9. 셋업 판정 가능 여부 ──
conds = {("2026-11-05", "AAA"): "pullback", ("2026-11-05", "BBB"): "rs_rebound"}
check("AI 판단 부서 → N/A", TS.setup_of({"depts": "analyst-desk, swing-lab", "signal_date": "2026-11-05", "ticker": "AAA"}, conds)[0] is None)
check("swing-lab → 규칙 셋업", TS.setup_of({"depts": "swing-lab", "signal_date": "2026-11-05", "ticker": "AAA"}, conds)[0] == ["swing-lab"])
check("chart-rules pullback → 규칙 셋업", TS.setup_of({"depts": "chart-rules", "signal_date": "2026-11-05", "ticker": "AAA"}, conds)[0] == ["chart-rules:pullback"])
check("chart-rules rs_rebound → N/A (유니버스 순위)", TS.setup_of({"depts": "chart-rules", "signal_date": "2026-11-05", "ticker": "BBB"}, conds)[0] is None)
check("chart-rules 여러 조건 → 종목 혼자 판정되는 조건만", TS.setup_of({"depts": "chart-rules", "signal_date": "d", "ticker": "X"}, {("d", "X"): "pullback|rs_rebound"})[0] == ["chart-rules:pullback"])
check("부서 코드가 없으면 N/A", TS.mask_for("swing-lab", {"AAA": h_df}, ["AAA"], h_df["Close"], None, Path("/nonexistent"))[0] is None)

# ── 10. 관망 판정 ──
log = pd.DataFrame({"signal_date": ["2026-11-06", "2026-11-06"], "ticker": ["AAA", "BBB"], "decision": ["통과", "거절"], "depts": ["earnings-ai", "analyst-desk"],
                    "fails": ["", "이미 보유·진입 대기 중 (중복)"], "sector": ["Energy", None], "earnings": [None, "2026-11-17"]})
cands = pd.DataFrame({"date": ["2026-11-05", "2026-11-06", "2026-11-04", "2026-11-06", "2026-11-06", "2026-11-03"],
                      "dept": ["earnings-ai", "swing-lab", "swing-lab", "swing-lab", "chart-rules", "swing-lab"],
                      "ticker": ["AAA", "BBB", "AAA", "CCC", "CCC", "DDD"], "score": 1.0})
w = RUN.watch_signals(cands, log, max_lag=1)
check("관망: 티켓이 된 후보(하루 늦은 것 포함)는 빼고, 시작일 전 후보도 뺀다", [x["id"] for x in w] == ["2026-11-04-AAA", "2026-11-06-CCC"], str([x["id"] for x in w]))
check("관망: 같은 날 같은 종목은 부서를 합쳐 한 줄", w[1]["depts"] == "chart-rules, swing-lab" and w[1]["group"] == "관망")
gs = RUN.gate_signals(log)
check("승인·거절: 게이트 로그 그대로, 열쇠 = 신호일-종목", [(x["id"], x["group"]) for x in gs] == [("2026-11-06-AAA", "승인"), ("2026-11-06-BBB", "거절")])

# ── 11. 예측 → 채점 흐름 (덧붙이기만, 기다림, Brier) ──
px = {"SPY": fake(420, seed=9), "AAA": fake(420, seed=21), "BBB": fake(420, seed=22), "CCC": fake(420, seed=23)}
d_old, d_last = px["SPY"].index[-30].strftime("%Y-%m-%d"), px["SPY"].index[-1].strftime("%Y-%m-%d")
todo = [{"id": f"{d_old}-AAA", "signal_date": d_old, "ticker": "AAA", "group": "승인", "depts": "earnings-ai", "sector": "Energy", "earnings": None, "fails": ""},
        {"id": f"{d_old}-BBB", "signal_date": d_old, "ticker": "BBB", "group": "거절", "depts": "analyst-desk", "sector": None, "earnings": None, "fails": "이미 보유·진입 대기 중 (중복)"},
        {"id": f"{d_old}-CCC", "signal_date": d_old, "ticker": "CCC", "group": "관망", "depts": "swing-lab", "sector": None, "earnings": None, "fails": ""},
        {"id": f"{d_last}-CCC", "signal_date": d_last, "ticker": "CCC", "group": "관망", "depts": "analyst-desk", "sector": None, "earnings": None, "fails": ""},
        {"id": "2099-01-01-AAA", "signal_date": "2099-01-01", "ticker": "AAA", "group": "관망", "depts": "analyst-desk", "sector": None, "earnings": None, "fails": ""},
        {"id": f"{d_old}-ZZZ", "signal_date": d_old, "ticker": "ZZZ", "group": "관망", "depts": "analyst-desk", "sector": None, "earnings": None, "fails": ""}]
rows, wait = RUN.predict_new(todo, px, RULES, HOLD, None, {}, {}, [], "t", n_paths=1000)
rows2, _ = RUN.predict_new(todo, px, RULES, HOLD, None, {}, {}, [], "t", n_paths=1000)
check("실행 전체 재현: 두 번 돌려도 같은 예측 줄", rows == rows2 and len(rows) == 4)
check("신호일 일봉이 없거나 시세가 없는 신호는 적지 않고 기다린다", sorted(wait) == sorted(["2099-01-01-AAA", f"{d_old}-ZZZ"]))
check("그날 계산 = daily, 지난 신호 = backfill", {r["id"]: r["mode"] for r in rows}[f"{d_last}-CCC"] == "daily" and rows[0]["mode"] == "backfill")
swing = next(r for r in rows if r["id"] == f"{d_old}-CCC")
check("규칙 셋업인데 부서 코드·수정주가가 없으면 과거 셋업 N/A + 이유", swing["hist_n"] is None and swing["hist_note"].startswith("N/A"), swing["hist_note"])

none = pd.DataFrame()
sc, w0 = RUN.score_new(rows, set(), px, RULES, HOLD, none, "t")
ids = {s["id"]: s for s in sc}
check("채점: 관망·중복 거절은 가상 결과로, 승인은 기존 기록이 올 때까지 기다림, 진행 중은 기다림",
      set(ids) == {f"{d_old}-BBB", f"{d_old}-CCC"} and w0 == 2 and all(s["src"] == "virtual" for s in sc), str((list(ids), w0)))
x = ids[f"{d_old}-CCC"]
y = float(x["kind"] == "target")
check("Brier = (예측 − 실제)²", abs(x["brier_target"] - (x["p_target_first"] - y) ** 2) < 1e-6 and 0 <= x["brier_multi"] <= 2)
virt = TM.replay(px["AAA"], d_old, TM.plan_params(RULES, HOLD, pd.Timestamp(d_old) + pd.Timedelta(days=1)))
trades = pd.DataFrame([{"book": "V0", "id": f"{d_old}-AAA", "status": "closed", "reason": "손절", "r": -1.0, "exit_date": virt["exit_date"], "mae_r": -1.0, "mfe_r": 0.3, "asof": d_last}])
sc2, _ = RUN.score_new(rows, set(ids), px, RULES, HOLD, trades, "t")
check("채점: 기존 MAE/MFE 기록이 있으면 그 결과를 쓴다 (같은 id)", len(sc2) == 1 and sc2[0]["src"] == "research:V0" and sc2[0]["kind"] == "stop" and sc2[0]["mae_r"] == -1.0 and sc2[0]["virt_match"] in (True, False))
check("채점: 이미 채점한 신호는 다시 채점하지 않는다", RUN.score_new(rows, set(ids) | {f"{d_old}-AAA"}, px, RULES, HOLD, trades, "t")[0] == [])
canc = trades.assign(status="cancelled", reason="수량 0 (진입 취소)")
sc3, _ = RUN.score_new(rows, set(ids), px, RULES, HOLD, canc, "t")
check("채점: 진입 취소는 '진입 안 함' — Brier 에서 뺀다", sc3[0]["kind"] == "no_entry" and "brier_target" not in sc3[0])

# ── 11-1. 미래 참조 방지 (과거 재계산에서 신호일 뒤 일봉·그때 몰랐던 실적일이 들어가지 않는다) ──
def wreck(d: pd.DataFrame, day) -> pd.DataFrame:
    """신호일 뒤 일봉을 전혀 다른 값으로 바꾼다 (결과가 같아야 미래를 안 본 것)."""
    out = d.copy()
    later = out.index > pd.Timestamp(day)
    out.loc[later, ["Open", "High", "Low", "Close"]] *= 3.7
    out.loc[later, "Volume"] = 1.0
    return out


def with_adj(d: pd.DataFrame, cut) -> pd.DataFrame:
    """신호일 뒤(cut)에 배당이 있었던 것처럼 Adj Close 를 붙인다 (그 전 날짜 전체가 0.97 배)."""
    out = d.copy()
    out["Adj Close"] = out["Close"] * np.where(out.index <= pd.Timestamp(cut), 0.97, 1.0)
    return out


m_fut = TM.monte_carlo(wreck(df, sig), sig, pp, TM.seed_for("2026-01-01-TEST"), n_paths=2000)
check("미래 참조: 신호일 뒤 일봉을 바꿔도 몬테카를로 결과가 같다", m_fut == a)
fut_dates = e_dates + [sig_e + B(2), sig_e + B(9)]
check("미래 참조: 신호일 뒤 실적일은 표본 분리·반응 봉에 쓰이지 않는다",
      TM.monte_carlo(e_df, sig_e, pp_e, 11, earn_dates=fut_dates, earnings_date=sig_e + B(30), n_paths=4000) == no_e)

seen = {}


def fake_mask(keys, frames_, tickers, spy_close, earnings, root=None):
    """부서 규칙 대신 쓰는 가짜 셋업 (종가가 20일 평균 아래). 넘겨받은 자료의 마지막 날짜·실적일을 기록해 둔다."""
    seen["last"] = max(f.index[-1] for f in frames_.values())
    seen["spy_last"] = spy_close.index[-1]
    seen["earn_max"] = max((d for v in (earnings or {}).values() for d in v), default=None)
    seen["close_last"] = {t: float(f["Close"].iloc[-1]) for t, f in frames_.items()}
    c = pd.DataFrame({t: frames_[t]["Close"] for t in tickers})
    return (c < c.rolling(20).mean()), ""


real_mask, TS.combined_mask = TS.combined_mask, fake_mask
long_px = {t: with_adj(fake(900, seed=30 + i, start="2023-01-02"), "2026-01-01") for i, t in enumerate(["SPY", "AAA", "BBB"])}
day_b = long_px["SPY"].index[-40]
d_b = day_b.strftime("%Y-%m-%d")
cache = {"AAA": [long_px["SPY"].index[i] for i in (500, 650, 800)] + [day_b + B(3)], "BBB": [day_b + B(5)]}
sig_b = [{"id": f"{d_b}-AAA", "signal_date": d_b, "ticker": "AAA", "group": "관망", "depts": "swing-lab", "sector": "Energy", "earnings": None, "fails": ""}]
args = (RULES, HOLD, cache, {}, {"AAA": "Energy", "BBB": "Energy"}, ["AAA", "BBB"], "t")
r_a, _ = RUN.predict_new(sig_b, long_px, *args, n_paths=1000)
seen_a = dict(seen)
r_b, _ = RUN.predict_new(sig_b, {t: wreck(d, day_b) for t, d in long_px.items()}, *args, n_paths=1000)
check("미래 참조: 과거 재계산은 신호일 뒤 일봉을 바꿔도 예측 줄(확률·과거 셋업)이 같다", r_a == r_b and r_a[0]["mode"] == "backfill" and r_a[0]["hist_n"] is not None, str(r_a[0]["hist_note"]))
check("미래 참조: 부서 규칙 코드에 넘기는 일봉은 신호일까지만", seen_a["last"] == day_b and seen_a["spy_last"] == day_b)
check("미래 참조: 부서 규칙 코드에 넘기는 실적일은 신호일까지만", seen_a["earn_max"] is not None and seen_a["earn_max"] <= day_b)
check("미래 참조: 수정주가 배율은 신호일 기준 (신호일 수정 종가 = 실제 종가)", abs(seen_a["close_last"]["AAA"] - float(long_px["AAA"]["Close"][day_b])) < 1e-9)
check("미래 참조: 과거 재계산은 지금 캐시의 '다음 실적일'을 쓰지 않는다 (N/A)", r_a[0]["earnings_in_horizon"] is None and r_a[0]["earnings_date"] is None)
check("미래 참조: 과거 실적 봉 분리는 신호일까지의 실적일만", r_a[0]["earn_sample_n"] == 3)
today_px = {t: d[d.index <= day_b] for t, d in long_px.items()}
r_d, _ = RUN.predict_new(sig_b, today_px, *args, n_paths=1000)
check("그날 계산(daily)은 캐시의 예정 실적일을 쓴다 (그날 알 수 있는 값)", r_d[0]["mode"] == "daily" and r_d[0]["earnings_in_horizon"] is True)
gate_e = [dict(sig_b[0], earnings=(day_b + B(2)).strftime("%Y-%m-%d"))]
check("게이트 로그에 적힌 실적일(신호일에 기록된 값)은 과거 재계산에서도 쓴다", RUN.predict_new(gate_e, long_px, *args, n_paths=1000)[0][0]["earnings_in_horizon"] is True)
TS.combined_mask = real_mask

# ── 11-2. target_R · drift 0 버전 ──
check("예측 줄에 target_R 과 drift 0 필드가 있다", rec["target_R"] == 2.0 and all(rec[k] is not None for k in ("p_target_first_d0", "p_stop_first_d0", "ev_R_d0")))
up = fake(420, seed=77)
up[["Open", "High", "Low", "Close"]] = up[["Open", "High", "Low", "Close"]].mul(np.exp(0.004 * np.arange(420)), axis=0)   # 강한 오름 추세를 심는다
m_up = TM.monte_carlo(up, up.index[-1], PP0, 5, n_paths=4000)
check("오름 추세 표본: drift 0 버전은 목표 확률·ev_R 이 더 낮다", m_up["drift_atr_per_day"] > 0.05 and m_up["d0"]["p_target_first"] < m_up["ex"]["p_target_first"] - 0.05
      and m_up["d0"]["ev_R"] < m_up["ex"]["ev_R"], f"{m_up['drift_atr_per_day']} {m_up['d0']} {m_up['ex']}")
x0, mc0 = TM.demean(TM.normalize(up).to_numpy()[-250:], np.ones(250, dtype=bool))
check("drift 0 표본: 평균 갭·평균 종가 변동이 0, 고가 ≥ 시가·종가 ≥ 저가", abs(x0[:, 0].mean()) < 1e-12 and abs(x0[:, 3].mean()) < 1e-12
      and (x0[:, 1] >= np.maximum(x0[:, 0], x0[:, 3]) - 1e-12).all() and (x0[:, 2] <= np.minimum(x0[:, 0], x0[:, 3]) + 1e-12).all())
check("고정 표본(매일 같은 폭 상승): drift 0 이면 목표에 닿지 못한다", m["d0"]["p_target_first"] == 0.0 and m["d0"]["p_stop_first"] == 0.0 and abs(m["d0"]["ev_R"]) < 1e-6, str(m["d0"]))
check("drift 0 도 같은 seed 면 같은 결과", TM.monte_carlo(up, up.index[-1], PP0, 5, n_paths=4000)["d0"] == m_up["d0"])
check("실적 포함이 대표 값이면 drift 0 도 실적 포함 버전", in_e["d0"] != no_e["d0"] and in_e["d0"]["p_stop_first"] > no_e["d0"]["p_stop_first"])

# ── 12. 요약·보정표·카드 ──
s_few = TR.summarize(rows, sc + sc2, d_last)
check("채점 20건 미만 → Brier·보정표·실제 평균 R 은 N/A (건수만)", s_few["score_all"]["n"] == 3 and s_few["score_all"]["brier_target"] is None
      and s_few["score_all"]["calibration"] is None and s_few["groups"]["관망"]["avg_R_actual"] is None)
check("그룹별 평균 ev_R 은 예측 건수만으로 계산", s_few["groups"]["관망"]["n_pred"] == 2 and s_few["groups"]["관망"]["avg_ev_R"] is not None and s_few["groups"]["승인"]["n_signals"] == 1)
many = [{"id": str(i), "group": "승인", "mode": "daily", "kind": "target" if i % 4 == 0 else "stop", "R": 2.0 if i % 4 == 0 else -1.0,
         "p_target_first": 0.25, "p_stop_first": 0.75, "p_neither": 0.0, "brier_target": (0.25 - (i % 4 == 0)) ** 2,
         "brier_stop": (0.75 - (i % 4 != 0)) ** 2, "brier_multi": 2 * (0.25 - (i % 4 == 0)) ** 2} for i in range(40)]
s_many = TR.summarize(rows, many, d_last)
cal = s_many["score_all"]["calibration"]
check("보정표: 예측 25% 구간의 실제 비율 25%, Brier = 0.1875", cal[1]["n"] == 40 and cal[1]["actual"] == 0.25 and abs(s_many["score_all"]["brier_target"] - 0.1875) < 1e-9
      and s_many["score_all"]["brier_target_base"] == 0.1875 and cal[0]["actual"] is None, str(cal))
check("실제 평균 R: 20건 이상이면 표시", s_many["groups"]["승인"]["avg_R_actual"] == -0.25)
early = [dict(x, mature_date="2026-12-31") for x in many[:30]] + [dict(x, mature_date="2026-11-10") for x in many[30:]]
s_early = TR.summarize(rows, early, d_last, "2026-11-20")
check("보유 기간이 안 지난 신호의 채점은 통계에서 뺀다 (건수만 따로)", s_early["score_all"]["n"] == 10 and s_early["n_early"] == 30 and s_early["score_all"]["brier_target"] is None)
check("채점 줄에 보유 기간이 끝나는 날이 적힌다", all(pd.Timestamp(x["mature_date"]) == pd.bdate_range(pd.Timestamp(d_old) + pd.tseries.offsets.BDay(1), periods=HOLD)[-1] for x in sc))
# 기준선: 같은 그룹의 과거 실제 비율로 예측했을 때와 비교 (그 신호일 전에 보유 기간이 끝난 신호만 쓴다)
def scored_row(i, group, day, p, kind):
    return {"id": f"{group}{i}", "group": group, "mode": "daily", "kind": kind, "R": 0.0, "signal_date": day, "mature_date": day,
            "p_target_first": p, "p_stop_first": 1 - p, "p_neither": 0.0, "brier_target": (p - (kind == "target")) ** 2, "brier_stop": 0.0, "brier_multi": 0.0}


days = [x.strftime("%Y-%m-%d") for x in pd.bdate_range("2026-01-05", periods=60)]
good = [scored_row(i, "승인", d, 0.9 if i % 2 else 0.1, "target" if i % 2 else "stop") for i, d in enumerate(days)]
bl = TR.summarize([], good, None)["score_all"]["baseline"]
check("기준선: 첫 신호는 과거가 없어 비교에서 빠진다", bl["n"] == 59)
check("기준선: 잘 맞는 예측(Brier 0.01)은 과거 비율 기준선(약 0.25)보다 낫다", bl["better"] is True and abs(bl["brier_tm"] - 0.01) < 1e-9 and 0.2 < bl["brier_group_rate"] < 0.3, str(bl))
bad = [dict(x, p_target_first=1 - x["p_target_first"]) for x in good]
check("기준선: 거꾸로 맞히는 예측은 기준선보다 낫지 않다", TR.summarize([], bad, None)["score_all"]["baseline"]["better"] is False)
other = [scored_row(i, "관망", d, 0.5, "target") for i, d in enumerate(days)]
bl2 = TR.group_baseline([good[-1]], good + other)
check("기준선: 같은 그룹의 과거만 쓴다 (다른 그룹·같은 날·미래 신호 제외)", abs(bl2["n"] - 1) == 0 and TR.group_baseline(good[:1], good + other)["n"] == 0)
p_prior = sum(x["kind"] == "target" for x in good[:-1]) / 59
check("기준선: 예측값 = 그 전까지의 실제 목표 도달 비율", abs(TR.group_baseline(good, good)["brier_group_rate"] - np.mean([(sum(y["kind"] == "target" for y in good[:i]) / i - (x["kind"] == "target")) ** 2 for i, x in enumerate(good) if i])) < 1e-4 and 0 < p_prior < 1)
check("기준선: 비교 가능 20건 미만이면 N/A", TR.summarize([], good[:15], None)["score_all"]["baseline"]["better"] is None)
check("보고서·주간 요약에 기준선 비교 결과가 적힌다", "기준선보다 낫다" in TR.markdown(TR.summarize([], good, None), [], good, {}) and "기준선보다 나음" in TR.weekly_lines(TR.summarize([], good, None))[-1]
      and "기준선보다 나음" in TR.card_html(TR.summarize([], good, None)))
h1, h2 = TR.card_html(s_few), TR.card_html(s_many)
check("카드: 표본 부족이면 그래프 대신 안내문", "Time Machine" in h1 and "N/A" in h1 and "polyline" not in h1 and "<circle" not in h1)
check("카드: 표본이 차면 보정 그래프(점)와 그룹 막대", "<circle" in h2 and "<rect" in h2 and "보정 그래프" in h2)
md = TR.markdown(s_few, rows, sc + sc2, {"run_utc": "t", "seconds": 1})
check("보고서: 표본 부족 문구와 예측 표", "표본 부족" in md and f"| {d_last} | CCC | 관망 |" in md)
wk = TR.weekly_lines(s_few)
check("주간 요약 줄: 5줄, 표본 부족은 N/A·판단 보류, 건수와 신호일 수", len(wk) == 5 and "N/A" in wk[-1] and "판단 보류" in wk[-2] and "일)" in wk[-2])

# ── 13. 초과 성과(excess_R)와 평가 기준 (방법 5-1절) ──
check("채점 줄에 excess_R = 실제 R − ev_R_d0", all(abs(v["excess_R"] - (v["R"] - v["ev_R_d0"])) < 1e-4 for v in sc) and all("excess_R" in v for v in sc + sc2))
check("진입 취소 채점 줄에는 excess_R 이 없다", "excess_R" not in sc3[0])
old = [{k: v for k, v in sc[0].items() if k not in ("excess_R", "ev_R_d0", "p_target_first_d0")}]
check("예전 채점 줄(excess_R 없음)은 예측 줄에서 읽어 같은 값으로 채운다", TR.enrich(old, rows)[0]["excess_R"] == sc[0]["excess_R"] and "excess_R" not in old[0])


KINDS = ("target", "stop", "neither")


def ev_rows(group, n, mean_ex=0.0, tm="sharp", d0="flat", per_day=1, seed=0):
    """평가 시험용 채점 줄: 하루 per_day 건씩 n 건, 결과는 목표·손절·미도달이 차례로. excess_R 은 표준편차 약 1 인 고정 seed 잡음이고 평균은 정확히 mean_ex.
    예측 종류: sharp = 맞는 결과에 0.8, wrong = 틀린 결과에 0.8, flat = 셋 다 1/3, mix = 고정 seed 로 sharp·wrong 을 섞어 평균 차이가 0 근처."""
    rng = np.random.default_rng(1000 + seed + sum(map(ord, group)))
    noise = rng.normal(0, 1, n)
    noise -= noise.mean()
    coin = rng.random(n) < 0.568   # sharp(−0.61)·wrong(+0.79) 의 평균 차이가 0 근처가 되는 비율

    def probs(mode, i, kind):
        if mode == "mix":
            mode = "sharp" if coin[i] else "wrong"
        if mode == "flat":
            return 1 / 3, 1 / 3
        hot = kind if mode == "sharp" else KINDS[(KINDS.index(kind) + 1) % 3]
        return (0.8 if hot == "target" else 0.1), (0.8 if hot == "stop" else 0.1)
    dates = [x.strftime("%Y-%m-%d") for x in pd.bdate_range("2025-01-06", periods=-(-n // per_day))]
    out = []
    for i in range(n):
        kind, d = KINDS[i % 3], dates[i // per_day]
        pt, ps = probs(tm, i, kind)
        qt, qs = probs(d0, i, kind)
        ex_r = mean_ex + float(noise[i])
        out.append({"id": f"{group}{i}", "group": group, "mode": "daily", "kind": kind, "signal_date": d, "mature_date": d, "R": ex_r, "ev_R_d0": 0.0,
                    "excess_R": ex_r, "p_target_first": pt, "p_stop_first": ps, "p_neither": 1 - pt - ps, "p_target_first_d0": qt, "p_stop_first_d0": qs,
                    "brier_target": (pt - (kind == "target")) ** 2, "brier_stop": 0.0, "brier_multi": TR.multi_brier(pt, ps, kind)})
    return out


def ev(*groups):
    return TR.summarize([], [r for g in groups for r in g], None)["eval"]


check("다중 Brier: 완벽 0, 셋 다 1/3 이면 2/3, 정반대면 2", TR.multi_brier(1, 0, "target") == 0 and abs(TR.multi_brier(1 / 3, 1 / 3, "neither") - 2 / 3) < 1e-12 and TR.multi_brier(1, 0, "stop") == 2)
check("다중 Brier: 미도달도 센다 (목표만 보는 Brier 와 다름)", abs(TR.multi_brier(0.1, 0.1, "neither") - 0.06) < 1e-12 and abs(TR.multi_brier(0.1, 0.8, "neither") - 1.46) < 1e-9)

# (a) 신호일 블록으로 짝지어 다시 뽑기 판정
e_big = ev(ev_rows("승인", 90), ev_rows("거절", 90), ev_rows("관망", 90))
A = e_big["a"]["승인"]
check("(a-1) 큰 차이: 잘 맞는 예측 vs 과거 비율 기준선 → 기준 충족 (구간 전체가 0 아래)", A["a1_tm_vs_base"]["verdict"] == "기준 충족" and A["a1_tm_vs_base"]["ci_hi"] < 0 and A["n_compare"] == 89 and A["n_days_compare"] == 89, str(A["a1_tm_vs_base"]))
e_d0bad = ev(ev_rows("승인", 90, d0="wrong"), ev_rows("거절", 90), ev_rows("관망", 90))["a"]["승인"]["a2_d0_vs_base"]
check("(a-2) drift 0 예측이 기준선보다 못하면 → 기준 미충족", e_d0bad["verdict"] == "기준 미충족" and e_d0bad["ci_lo"] > 0, str(e_d0bad))
check("(a-2) 는 (a-1) 과 따로 판정한다 (같은 기준선, 같은 신호 묶음)", A["a2_d0_vs_base"]["verdict"] in ("기준 충족", "기준 미충족") and A["brier_group_rate"] is not None
      and abs(A["brier_d0"] - 2 / 3) < 1e-4 and abs(A["brier_tm"] - 0.06) < 1e-4)
check("(a') 큰 차이: drift 포함이 drift 0 보다 낫다 → 기준 충족", A["a3_tm_vs_d0"]["verdict"] == "기준 충족" and A["a3_tm_vs_d0"]["diff"] < -0.5)
e_same = ev(ev_rows("승인", 90, tm="sharp", d0="sharp"), ev_rows("거절", 90), ev_rows("관망", 90))["a"]["승인"]["a3_tm_vs_d0"]
check("(a') 차이 정확히 0 (두 예측이 같음) → 기준 충족이 아니다", e_same["verdict"] == "기준 미충족" and e_same["diff"] == 0 and e_same["ci_lo"] == 0 == e_same["ci_hi"], str(e_same))
e_mix = ev(ev_rows("승인", 90, tm="mix", d0="flat", seed=2), ev_rows("거절", 90), ev_rows("관망", 90))["a"]["승인"]["a3_tm_vs_d0"]
check("(a') 들쭉날쭉(반은 낫고 반은 못함): 구간이 0 을 포함 → 기준 미충족", e_mix["verdict"] == "기준 미충족" and e_mix["ci_lo"] < 0 < e_mix["ci_hi"], str(e_mix))
e_bad = ev(ev_rows("승인", 90, tm="wrong"), ev_rows("거절", 90), ev_rows("관망", 90))["a"]["승인"]
check("(a-1) 거꾸로 맞히는 예측 (구간 전체가 0 위) → 기준 미충족", e_bad["a1_tm_vs_base"]["verdict"] == "기준 미충족" and e_bad["a1_tm_vs_base"]["ci_lo"] > 0)
e_few = ev(ev_rows("승인", 50), ev_rows("거절", 30), ev_rows("관망", 15))
check("(a) 비교 가능 50건 미만 → 판단 보류 (20건 이상이면 숫자·구간은 참고로 적음)", e_few["a"]["승인"]["a1_tm_vs_base"]["verdict"] == "판단 보류" and e_few["a"]["승인"]["n_compare"] == 49
      and e_few["a"]["승인"]["a1_tm_vs_base"]["ci_hi"] < 0 and e_few["a"]["관망"]["a1_tm_vs_base"]["diff"] is None and e_few["a"]["관망"]["brier_tm"] is None)
e_days = ev(ev_rows("승인", 96, per_day=6), ev_rows("거절", 90), ev_rows("관망", 90))
check("(a) 50건이 넘어도 신호일이 20일 미만이면 → 판단 보류", e_days["a"]["승인"]["a1_tm_vs_base"]["verdict"] == "판단 보류" and e_days["a"]["승인"]["n_compare"] == 90 and e_days["a"]["승인"]["n_days_compare"] == 15
      and e_days["excess"]["승인"]["status"] == "판단 보류" and e_days["excess"]["승인"]["n"] == 96 and e_days["excess"]["승인"]["n_days"] == 16 and e_days["b"]["verdict"] == "판단 보류")
check("(a) 50건 + 20일이면 판정한다", ev(ev_rows("승인", 105, per_day=5), ev_rows("거절", 90), ev_rows("관망", 90))["a"]["승인"]["a1_tm_vs_base"]["verdict"] == "기준 충족")
check("(a) 고정 seed: 다시 계산해도 같은 구간", ev(ev_rows("승인", 90, tm="mix"), ev_rows("거절", 90), ev_rows("관망", 90)) == ev(ev_rows("승인", 90, tm="mix"), ev_rows("거절", 90), ev_rows("관망", 90))
      and TR.N_BOOT == 10_000 and e_big["a"]["승인"]["a1_tm_vs_base"]["seed"] != e_big["a"]["거절"]["a1_tm_vs_base"]["seed"])
check("판정은 신호일 단위·5일 블록이 기본값", e_big["unit"] == "day" and e_big["day_block"] == 5 == TR.DAY_BLOCK and A["a1_tm_vs_base"]["unit"] == "day" and e_big["b"]["pairs"]["승인−거절"]["unit"] == "day")
ix = TR.day_block_index(np.random.default_rng(1), 23)
check("블록 다시 뽑기: 연속 5 신호일 묶음을 이어 붙여 원래 날짜 수만큼", ix.shape == (10_000, 23) and (np.diff(ix[:, :5], axis=1) == 1).all() and (np.diff(ix[:, 5:10], axis=1) == 1).all()
      and ix.min() == 0 and ix.max() == 22)

# 같은 날 신호들이 완전히 같이 움직이는 자료: 신호 단위로는 '충족'이 나오지만 날짜 단위로는 안 나온다
d30 = [x.strftime("%Y-%m-%d") for x in pd.bdate_range("2025-01-06", periods=30)]
ds300 = [d for d in d30 for _ in range(10)]
day_eff = np.random.default_rng(2).normal(-0.06, 0.3, 30)          # 날짜마다 하나의 값, 그날 신호 10건이 모두 같은 값
same_day = [float(x) for x in day_eff for _ in range(10)]
c_sig, c_day = TR.boot_diff(same_day, [0.0] * 300, ds300, "t", unit="signal"), TR.boot_diff(same_day, [0.0] * 300, ds300, "t")
check("같은 날 신호가 같이 움직일 때 (a): 신호 단위는 충족, 날짜 단위는 충족이 아니다", c_sig["better"] is True and c_day["better"] is False and c_day["ci_hi"] > 0 > c_sig["ci_hi"]
      and c_day["ci_hi"] - c_day["ci_lo"] > 1.5 * (c_sig["ci_hi"] - c_sig["ci_lo"]), f"{c_sig} {c_day}")
r2 = np.random.default_rng(1002)
g_a = (ds300, [float(x) for x in r2.normal(0.12, 0.3, 30) for _ in range(10)])
g_b = (ds300, [float(x) for x in r2.normal(0.0, 0.3, 30) for _ in range(10)])
p_sig, p_day = TR.excess_pair(g_a, g_b, "t", unit="signal"), TR.excess_pair(g_a, g_b, "t")
check("같은 날 신호가 같이 움직일 때 (b): 신호 단위는 충족, 날짜 단위는 충족이 아니다", p_sig["verdict"] == "기준 충족" and p_day["verdict"] == "판단 보류" and p_day["two_se"] > 2 * p_sig["two_se"], f"{p_sig} {p_day}")
one_day = TR.boot_se({"g": (ds300, same_day)}, "t")["se"]["g"]
check("날짜 블록 표준오차는 신호 단위 표준오차보다 뚜렷이 크다 (같은 날 신호를 한 덩어리로 봄)", one_day > 1.5 * TR.boot_se({"g": (ds300, same_day)}, "t", unit="signal")["se"]["g"])
check("신호일이 10일(블록 2개) 미만이면 구간·표준오차를 내지 않는다", TR.boot_diff(same_day[:90], [0.0] * 90, ds300[:90], "t")["ci_lo"] is None
      and TR.boot_se({"g": (ds300[:90], same_day[:90])}, "t")["se"]["g"] is None and TR.excess_pair((ds300[:90], g_a[1][:90]), (ds300[:90], g_b[1][:90]), "t")["verdict"] == "판단 보류")

# (b) 평균 excess_R 차이 vs 2×SE  (하루 1건·표준편차 약 1 → 60건씩이면 2×SE 가 0.3~0.45, 100건씩이면 0.2~0.35)
b = lambda ap, rj, wt, n=60, n_ap=None, per_day=1: ev(ev_rows("승인", n_ap or n, ap, per_day=per_day), ev_rows("거절", n, rj, per_day=per_day), ev_rows("관망", n, wt, per_day=per_day))["b"]   # noqa: E731
b_big = b(1.0, 0.0, 0.0)
check("(b) 큰 차이 (1.0 > 2×SE) 두 쌍 모두 → 기준 충족", b_big["verdict"] == "기준 충족" and abs(b_big["pairs"]["승인−거절"]["diff"] - 1.0) < 1e-9 and 0.2 < b_big["pairs"]["승인−거절"]["two_se"] < 0.6, str(b_big))
check("(b) 차이 0 → 기준 충족이 아니다 (기준 미충족)", b(0.0, 0.0, 0.0)["verdict"] == "기준 미충족")
check("(b) 승인이 더 낮음 → 기준 미충족", b(-0.2, 0.0, 0.0)["verdict"] == "기준 미충족")
check("(b) 차이가 양수지만 2×SE 미만, 100건 전 → 판단 보류", b(0.05, 0.0, 0.0)["verdict"] == "판단 보류" and b(0.05, 0.0, 0.0)["pairs"]["승인−거절"]["verdict"] == "판단 보류", str(b(0.05, 0.0, 0.0)))
check("(b) 차이가 양수지만 2×SE 미만, 그룹별 100건 + 40일 이후 → 기준 미충족", b(0.05, 0.0, 0.0, n=100)["verdict"] == "기준 미충족", str(b(0.05, 0.0, 0.0, n=100)))
check("(b) 100건이어도 신호일이 40일 미만이면 아직 판단 보류", b(0.05, 0.0, 0.0, n=105, per_day=3)["verdict"] == "판단 보류", str(b(0.05, 0.0, 0.0, n=105, per_day=3)))
check("(b) 한 그룹만 100건 미만이면 그 쌍은 아직 판단 보류", b(0.05, 0.0, 0.0, n=100, n_ap=99)["verdict"] == "판단 보류")
check("(b) 한 쌍은 충족·다른 쌍은 2×SE 미만 → 판단 보류", b(1.0, 0.0, 0.95)["verdict"] == "판단 보류" and b(1.0, 0.0, 0.95)["pairs"]["승인−거절"]["verdict"] == "기준 충족", str(b(1.0, 0.0, 0.95)))
check("(b) 한 쌍이라도 0 이하 → 기준 미충족", b(1.0, 0.0, 1.1)["verdict"] == "기준 미충족")
check("(b) 한 그룹이라도 50건 미만 → 판단 보류 (숫자는 20건부터 참고)", b(1.0, 0.0, 0.0, n_ap=49)["verdict"] == "판단 보류" and e_few["excess"]["거절"]["avg_excess_R"] is not None
      and e_few["excess"]["관망"]["avg_excess_R"] is None and e_few["excess"]["승인"]["status"] == "판단 가능" and e_few["excess"]["거절"]["status"] == "판단 보류")
allv = {e["b"]["verdict"] for e in (e_big, e_few, e_days)} | {v[k]["verdict"] for e in (e_big, e_few, e_days, {"a": {"x": e_bad}}) for v in e["a"].values() for k in TR.A_KEYS}
check("평가: 결론 문구는 '기준 충족/기준 미충족/판단 보류' 세 가지뿐", allv <= {"기준 충족", "기준 미충족", "판단 보류"} and (TR.MIN_JUDGE, TR.MIN_DAYS, TR.FULL_JUDGE, TR.FULL_DAYS) == (50, 20, 100, 40))
md_big = TR.markdown(TR.summarize([], ev_rows("승인", 90) + ev_rows("거절", 90, per_day=3) + ev_rows("관망", 90), None), [], [], {})
check("보고서: 다중 Brier·95% 구간·2×SE·신호 수와 신호일 수가 함께 적힌다", all(w in md_big for w in ("다중 분류 Brier", "95% 구간", "2×SE", "(a')", "신호일 수", "| 거절 | 90 | 30 |", "신호일 단위")))
md_ev = TR.markdown(TR.summarize(rows, sc + sc2, d_last), rows, sc + sc2, {})
check("보고서에 평가 절과 '판단 보류'가 적힌다", "## 평가 (방법 5-1절" in md_ev and "판단 보류" in md_ev and "excess_R" in md_ev)

# ---------- 섹터 기록 (관측용, 2026-11-15): 관망 신호의 섹터를 따로 적는다. 예측·채점 계산에는 넣지 않는다 ----------
import tm_sectors as SEC  # noqa: E402

cache = {"OLD": {"sector": "Energy", "src": "yahoo", "asof": "t0"}}
asked = []


def fake_lookup(t):
    asked.append(t)
    if t == "BAD":
        raise RuntimeError("야후 실패")
    return {"AAA": "Technology", "NONE": None}.get(t, "Utilities")


st = SEC.fill(cache, ["AAA", "LOG", "FEAT", "BAD", "NONE", "OLD", "AAA"], {"gate_log": {"LOG": "Healthcare", "OLD": "바뀐 값"}, "features": {"FEAT": "Industrials", "LOG": "다른 값"}},
              "t1", lookup=fake_lookup)
check("섹터 기록: 출처 순서(게이트 로그 → 특징표 → 야후), 아는 종목은 야후에 묻지 않음", cache["LOG"] == {"sector": "Healthcare", "src": "gate_log", "asof": "t1"}
      and cache["FEAT"]["src"] == "features" and cache["AAA"] == {"sector": "Technology", "src": "yahoo", "asof": "t1"} and sorted(asked) == ["AAA", "BAD", "NONE"], (cache, asked))
check("섹터 기록: 못 받은 종목은 적지 않는다 (N/A, 추정 없음) · 한 번 적은 값은 바꾸지 않는다", "BAD" not in cache and "NONE" not in cache and st["failed"] == ["BAD", "NONE"]
      and cache["OLD"] == {"sector": "Energy", "src": "yahoo", "asof": "t0"} and st["added"] == 3, st)
c2 = {}
st2 = SEC.fill(c2, [f"T{i}" for i in range(7)], {}, "t", lookup=lambda t: "Energy", max_lookups=3)
check("섹터 기록: 한 번 실행의 야후 조회 상한을 넘으면 다음 실행으로 미룬다", st2 == {"added": 3, "asked": 3, "failed": [], "skipped": 4} and len(c2) == 3, st2)
st3 = SEC.fill({}, ["A", "B"], {}, "t", lookup=lambda t: "Energy", max_lookups=0)
check("섹터 기록: 시세를 못 받은 실행에서는 야후에 묻지 않는다 (상한 0)", st3["asked"] == 0 and st3["added"] == 0 and st3["skipped"] == 2)
P_ = [{"signal_date": "2026-11-04", "ticker": "X1", "sector": "Energy"}, {"signal_date": "2026-11-04", "ticker": "AAA", "sector": None},
      {"signal_date": "2026-11-04", "ticker": "OLD", "sector": None}, {"signal_date": "2026-11-04", "ticker": "ZZZ", "sector": None},
      {"signal_date": "2026-11-05", "ticker": "ZZZ", "sector": None}]
comp = SEC.composition(P_, cache)
check("섹터 구성: 신호일별 건수·N/A·가장 많은 섹터 비중 (N/A 도 분모에 넣는다)", comp[0] == {"signal_date": "2026-11-04", "n": 4, "n_na": 1, "n_sectors": 2,
      "top_sector": "Energy", "top_n": 2, "top_share_pct": 50.0, "counts": {"Energy": 2, "Technology": 1}} and comp[1]["top_sector"] is None
      and comp[1]["top_share_pct"] is None and comp[1]["n_na"] == 1, comp)
check("섹터 구성: 예측 줄에 적힌 섹터가 기록보다 먼저", SEC.sector_of({"ticker": "OLD", "sector": "Financial Services"}, cache) == "Financial Services"
      and SEC.sector_of({"ticker": "QQQQ", "sector": None}, cache) is None)
md_sec = "\n".join(SEC.markdown(comp, st))
check("섹터 구성: 보고서 표와 못 받은 종목 표시", "| 2026-11-04 | 4 | 1 | 2 | Energy | 2 | 50.0% |" in md_sec and "| 2026-11-05 | 1 | 1 | 0 | N/A | 0 | N/A |" in md_sec
      and "못 받음 2종목 (BAD, NONE)" in md_sec and "판정에 쓰지 않는다" in md_sec)
import tempfile  # noqa: E402
tmpd = Path(tempfile.mkdtemp(prefix="tmsec-"))
SEC.save(tmpd / "sectors.json", cache)
check("섹터 기록: 저장했다 다시 읽으면 같다 (종목 순 정렬)", SEC.load(tmpd / "sectors.json") == cache and list(SEC.load(tmpd / "sectors.json")) == sorted(cache)
      and SEC.load(tmpd / "없음.json") == {})
# 예측 계산에는 섹터 기록을 넣지 않는다: 섹터가 비어 있는 관망 신호는 기록이 있어도 '같은 섹터 종목'이 없다 (예측 내용이 바뀌지 않게)
src_run = (REPO / "scripts" / "research" / "tm_run.py").read_text(encoding="utf-8")
check("섹터 기록은 예측·채점 계산에 쓰이지 않는다 (예측을 적은 뒤에만 부른다)", RUN.peers_of({"ticker": "AAA", "sector": None}, {}, ["AAA", "OLD"]) == []
      and src_run.index("SEC.fill(") > src_run.index('append_jsonl(DATA / "scored.jsonl"') and "SEC." not in src_run[src_run.index("def predict_new"):src_run.index("def main")])

print()
print("전체 통과" if not fails else f"실패 {len(fails)}건: {fails}")
sys.exit(1 if fails else 0)
