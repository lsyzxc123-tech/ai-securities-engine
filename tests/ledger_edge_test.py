"""가상 장부 경계 입력 시험 — 가짜 시세·가짜 장부만 쓴다 (인터넷·실제 장부·AI 호출 없음).

사용법: python3 tests/ledger_edge_test.py   (실패하면 종료 코드 1)
대상: scripts/gate.py 의 장부 계산 함수 (update_book·_check_exit·equity_curve·kill_switch·perf_stats·trade_stats·px_missing·freeze_equity).
지금 동작을 바꾸지 않는다. 지금 올바르게 동작하는 경계(빈 장부·휴장일·수량 0·음수 가격·결측 시세·비용 적용일·
장부 산술 정합)를 고정해, 뒤의 수정이 이 성질을 깨면 잡는다.
규칙 숫자는 자리 표시 값이다 (실제 한도는 비공개 저장소에만 있다).
"""
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import gate as G  # noqa: E402

# 자리 표시 규칙 (실제 값 아님)
RULES = {"account_usd": 50000,
         "risk": {"risk_per_trade_pct": 1.0, "max_position_pct": 20, "stop_atr": 2.0, "reward_risk": 3.0},
         "costs": {"slippage_bps": 20, "start_date": "2026-01-10"}}
KS_RULES = {"account_usd": 50000, "risk": {"daily_loss_halt_pct": 4, "weekly_loss_halt_pct": 8, "max_drawdown_halt_pct": 12}}
HOLD = 5

fails = []


def check(name, ok, detail=""):
    print(("통과 " if ok else "실패 ") + name + ("" if ok else f" — {detail}"))
    if not ok:
        fails.append(name)


def bars(idx, close=100.0, rng=1.0):
    """종가 일정, 고가·저가 = 종가 ± rng (ATR = 2·rng)."""
    c = np.full(len(idx), float(close))
    return pd.DataFrame({"Open": c, "High": c + rng, "Low": c - rng, "Close": c, "Volume": 1e6}, index=idx)


def row(**k):
    r = {c: None for c in G.BOOK_COLS}
    r.update(k)
    return r


def book(*rows):
    return pd.DataFrame(list(rows), columns=G.BOOK_COLS).astype(object)


def d(ts):
    return ts.strftime("%Y-%m-%d")


IDX = pd.bdate_range("2026-02-02", periods=40)   # 비용 적용일(01-10) 뒤

# 1) 빈 장부
eb = book()
check("빈 장부: update_book 줄 0", len(G.update_book(eb.copy(), {"SPY": bars(IDX)}, RULES, HOLD)) == 0)
ec = G.equity_curve(eb, {"SPY": bars(IDX)}, RULES["account_usd"])
check("빈 장부: 자산 = 시작 금액 한 줄 (마지막 거래일)",
      len(ec) == 1 and ec["equity"].iloc[0] == RULES["account_usd"] and ec["date"].iloc[0] == d(IDX[-1]), ec)
check("빈 장부: 거래 지표 n 0·나머지 None",
      G.trade_stats(eb) == {"n": 0, "win_pct": None, "payoff": None, "profit_factor": None, "avg_r": None})
ks = G.kill_switch(pd.DataFrame(columns=["date", "equity"]), KS_RULES)
check("빈 자산 기록: 킬스위치 발동 안 함", ks["halted"] is False and ks["dd_pct"] is None, ks)
check("기준 지수 없음: 자산 곡선 빈 표 (덮어쓰기 전 main 이 멈춤)", G.equity_curve(eb, {}, 1).empty)
check("빈 성적: perf_stats days 0", G.perf_stats([], RULES["account_usd"])["days"] == 0)

# 2) 휴장일: 신호 다음 '거래일' 시가 진입, 보유 기간은 거래일(봉) 수로 셈
hol = IDX[10]
idx_h = IDX.delete(10)                     # 평일 하루가 휴장
px = {"SPY": bars(idx_h), "AAA": bars(idx_h)}
b = G.update_book(book(row(id="h", ticker="AAA", signal_date=d(IDX[9]), status="pending", risk_scale=1.0)), px, RULES, HOLD)
r = b.iloc[0]
check("휴장일 다음 거래일에 진입", r["entry_date"] == d(IDX[11]), r["entry_date"])
n_bars = int(((idx_h >= pd.Timestamp(r["entry_date"])) & (idx_h <= pd.Timestamp(r["exit_date"]))).sum())
check("만료 청산 = 진입일 포함 HOLD 번째 봉", r["exit_reason"] == "보유기간 만료" and n_bars == HOLD, (r["exit_reason"], n_bars))
eq = G.equity_curve(b, px, RULES["account_usd"])
check("휴장일에는 자산 줄 없음", d(hol) not in set(eq["date"]))

# 3) 수량 0·음수 가격 → 진입 취소 (예외 없이)
wide = bars(IDX, rng=2000.0)               # 손절폭이 계좌보다 훨씬 큼
b = G.update_book(book(row(id="z", ticker="AAA", signal_date=d(IDX[20]), status="pending", risk_scale=1.0)),
                  {"SPY": bars(IDX), "AAA": wide}, RULES, HOLD)
check("수량 0 → '수량 0 (진입 취소)'", b.iloc[0]["status"] == "closed" and b.iloc[0]["exit_reason"] == "수량 0 (진입 취소)", b.iloc[0].to_dict())
neg = bars(IDX)
neg.iloc[21, neg.columns.get_loc("Open")] = -5.0
b = G.update_book(book(row(id="n", ticker="AAA", signal_date=d(IDX[20]), status="pending", risk_scale=1.0)),
                  {"SPY": bars(IDX), "AAA": neg}, RULES, HOLD)
check("음수 시가 → 진입 취소, 매수가 빈칸", b.iloc[0]["exit_reason"] == "수량 0 (진입 취소)" and b.iloc[0]["entry"] is None, b.iloc[0].to_dict())
b = G.update_book(book(row(id="s", ticker="AAA", signal_date=d(IDX[20]), status="pending", risk_scale=float("nan"))),
                  {"SPY": bars(IDX), "AAA": bars(IDX)}, RULES, HOLD)
b1 = G.update_book(book(row(id="s", ticker="AAA", signal_date=d(IDX[20]), status="pending", risk_scale=1.0)),
                   {"SPY": bars(IDX), "AAA": bars(IDX)}, RULES, HOLD)
check("risk_scale 빈칸(NaN) = 배수 1.0", b.iloc[0]["shares"] == b1.iloc[0]["shares"], (b.iloc[0]["shares"], b1.iloc[0]["shares"]))
b = G.update_book(book(row(id="o", ticker="AAA", signal_date="2026-01-01", status="open", entry_date=d(IDX[5]), entry=100.0,
                           stop=90.0, target=130.0, shares=0, risk_usd=0.0)), {"SPY": bars(IDX), "AAA": bars(IDX)}, RULES, HOLD)
check("위험 0 인 보유 줄: 예외 없이 청산, R 빈칸", b.iloc[0]["status"] == "closed" and b.iloc[0]["r_multiple"] is None, b.iloc[0].to_dict())

# 4) 결측 시세: 보유 종목 시세가 없으면 장부 last → 그것도 없으면 매수가로 평가하고 경고 목록에 남김
for last, want, basis in [(110.0, 50000 + 10 * 10, "장부의 직전 현재가"), (None, 50000, "매수가"), ("", 50000, "매수가")]:
    bk = book(row(id="m", ticker="ZZZ", signal_date="2026-01-01", status="open", entry_date=d(IDX[5]), entry=100.0,
                  stop=90.0, target=130.0, shares=10, risk_usd=100.0, last=last))
    v = G.equity_curve(bk, {"SPY": bars(IDX)}, RULES["account_usd"])["equity"].iloc[-1]
    m = G.px_missing(bk, {"SPY": bars(IDX)})
    check(f"결측 시세 last={last!r}: 평가 {want}, 근거 '{basis}'", v == want and m and m[0]["basis"] == basis, (v, m))
short = bars(IDX[:30])                      # 마지막 10일 시세 없음 → 직전 확정 종가
bk = book(row(id="m2", ticker="AAA", signal_date="2026-01-01", status="open", entry_date=d(IDX[5]), entry=90.0,
              stop=80.0, target=120.0, shares=10, risk_usd=100.0))
v = G.equity_curve(bk, {"SPY": bars(IDX), "AAA": short}, RULES["account_usd"])["equity"].iloc[-1]
m = G.px_missing(bk, {"SPY": bars(IDX), "AAA": short})
check("시세가 중간에 끊김: 직전 확정 종가로 평가 + 경고 asof", v == 50000 + 100 and m and m[0]["asof"] == d(IDX[29]), (v, m))

# 5) 체결 비용: 적용일 전 체결은 0, 뒤 체결은 매수 비싸게·매도 싸게
s = RULES["costs"]["slippage_bps"] / 1e4
check("비용 적용일 전 0", G.slip_on(RULES, "2026-01-09") == 0.0)
check("비용 적용일 당일부터", G.slip_on(RULES, "2026-01-10") == s)
check("비용 0 설정이면 0", G.slip_on({"costs": {"slippage_bps": 0}}, "2027-01-01") == 0.0)
check("costs 칸 없음이면 0", G.slip_on({}, "2027-01-01") == 0.0)

# 6) 손절·익절 체결 규칙 (갭·같은 날 둘 다)
def held(path, entry=100.0, stop=96.0, target=112.0, entry_day=0):
    bk = book(row(id="x", ticker="AAA", signal_date="2026-01-01", status="open", entry_date=d(path.index[entry_day]),
                  entry=entry, stop=stop, target=target, shares=10, risk_usd=(entry - stop) * 10))
    G._check_exit(bk, 0, path, RULES, HOLD)
    return bk.iloc[0]


p = bars(IDX[:6])
p.iloc[2, p.columns.get_loc("Open")] = 90.0
p.iloc[2, p.columns.get_loc("Low")] = 89.0
r = held(p)
check("갭 하락(다음 날): 시가로 손절, R < -1", r["exit_reason"] == "손절" and abs(r["exit"] - 90.0 * (1 - s)) < 1e-3 and r["r_multiple"] < -1, r.to_dict())
p = bars(IDX[:6])
p.iloc[0, p.columns.get_loc("Low")] = 90.0
r = held(p)
check("진입 당일 손절: 손절가로 체결(시가 아님)", r["exit_reason"] == "손절" and abs(r["exit"] - 96.0 * (1 - s)) < 1e-3, r.to_dict())
p = bars(IDX[:6])
p.iloc[1, p.columns.get_loc("Low")] = 90.0
p.iloc[1, p.columns.get_loc("High")] = 120.0
r = held(p)
check("같은 봉에 손절·익절 둘 다 → 손절 (보수적)", r["exit_reason"] == "손절", r.to_dict())
p = bars(IDX[:6])
p.iloc[3, p.columns.get_loc("Open")] = 115.0
p.iloc[3, p.columns.get_loc("High")] = 116.0
r = held(p)
check("갭 상승: 시가로 익절", r["exit_reason"] == "익절" and abs(r["exit"] - 115.0 * (1 - s)) < 1e-3, r.to_dict())

# 7) 장부 산술 정합: 여러 종목·여러 날 흐름 뒤 자산 = 시작 + 실현 합 + 평가 손익
rs = np.random.default_rng(20261221)
idx = pd.bdate_range("2026-03-02", periods=60)
pxs = {"SPY": bars(idx)}
for t in ["AAA", "BBB", "CCC", "DDD"]:
    c = 100 * np.exp(np.cumsum(rs.normal(0, 0.02, len(idx))))
    o = c * np.exp(rs.normal(0, 0.005, len(idx)))
    pxs[t] = pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.01, "Low": np.minimum(o, c) * 0.99, "Close": c, "Volume": 1e6}, index=idx)
bk = book(*[row(id=f"{t}{k}", ticker=t, signal_date=d(idx[20 + 9 * k]), status="pending", risk_scale=(1.0 if k % 2 else 0.5))
            for k, t in enumerate(["AAA", "BBB", "CCC", "DDD", "AAA"])])
for cut in range(21, len(idx) + 1, 3):     # 매일 실행처럼 시세를 조금씩 늘려 가며 갱신
    sub = {t: f.iloc[:cut] for t, f in pxs.items()}
    bk = G.update_book(bk, sub, RULES, HOLD)
    for i, r in bk.iterrows():
        if r["status"] == "open":
            bk.loc[i, "last"] = round(float(sub[r["ticker"]]["Close"].iloc[-1]), 4)
num = bk.copy()
for c in ["entry", "stop", "target", "shares", "risk_usd", "exit", "pnl_usd", "r_multiple", "last"]:
    num[c] = pd.to_numeric(num[c], errors="coerce")
cl, op = num[num["status"] == "closed"], num[num["status"] == "open"]
eq = G.equity_curve(bk, pxs, RULES["account_usd"])
lhs = RULES["account_usd"] + cl["pnl_usd"].sum() + ((op["last"] - op["entry"]) * op["shares"]).sum()
check(f"산술: 마지막 자산 = 시작 + 실현 + 평가 (청산 {len(cl)}·보유 {len(op)})", len(cl) >= 3 and abs(lhs - eq["equity"].iloc[-1]) < 0.05,
      (lhs, eq["equity"].iloc[-1]))
check("산술: 손익 = (청산가 − 매수가) × 수량", ((cl["exit"] - cl["entry"]) * cl["shares"] - cl["pnl_usd"]).abs().max() < 0.05)
check("산술: R = 손익 ÷ 위험", ((cl["pnl_usd"] / cl["risk_usd"]).round(2) - cl["r_multiple"]).abs().max() < 0.011)
ent = num[num["entry"].notna()]
check("산술: 위험 = 수량 × (매수가 − 손절가)", (ent["shares"] * (ent["entry"] - ent["stop"]) - ent["risk_usd"]).abs().max() < 0.05)
check("산술: 익절가 = 매수가 + RR × (매수가 − 손절가)",
      (ent["entry"] + RULES["risk"]["reward_risk"] * (ent["entry"] - ent["stop"]) - ent["target"]).abs().max() < 0.01)
check("수량: 정수·1 이상", bool((ent["shares"] >= 1).all() and (ent["shares"] % 1 == 0).all()))
ts = G.trade_stats(bk)
check("거래 지표 n = 청산 수", ts["n"] == len(cl), ts)
check("같은 종목 겹쳐 보유 없음(재진입은 청산 뒤)", all(
    g.sort_values("entry_date")["entry_date"].iloc[1:].reset_index(drop=True).ge(
        g.sort_values("entry_date")["exit_date"].iloc[:-1].fillna("9999").reset_index(drop=True)).all()
    for _, g in num[num["entry"].notna()].groupby("ticker") if len(g) > 1))

# 8) 킬스위치·성적 경계
one = pd.DataFrame({"date": ["2026-03-02"], "equity": [44000.0]})
k = G.kill_switch(one, KS_RULES)
check("자산 한 줄: 하루 손익 None, 시작 금액을 고점으로 낙폭 계산", k["day_pct"] is None and k["dd_pct"] == -12.0 and k["halted"], k)
k = G.kill_switch(pd.DataFrame({"date": ["2026-03-02", "2026-03-03"], "equity": [49000.0, 48500.0]}),
                  {**KS_RULES, "risk": {**KS_RULES["risk"], "halt_reset_date": "2026-04-01"}})
check("해제일이 마지막 줄보다 뒤: 낙폭 0 (예외 없음)", k["dd_pct"] == 0.0 and not k["halted"], k)
check("성적: 자산 0 → CAGR None (예외 없음)", G.perf_stats([25000, 0], 50000)["cagr_pct"] is None)
check("성적: 음수 자산 → CAGR None (예외 없음)", G.perf_stats([25000, -1], 50000)["cagr_pct"] is None)

# 9) 자산 기록 고정: 지난 줄은 그대로, 새 날짜만 덧붙임 (빈 파일·없는 파일은 새 값 그대로)
with tempfile.TemporaryDirectory() as tmp:
    pth = Path(tmp) / "eq.csv"
    new = pd.DataFrame({"date": ["2026-03-02", "2026-03-03", "2026-03-04"], "equity": [1.0, 2.0, 3.0]})
    check("고정: 파일 없음 → 새 값", G.freeze_equity(new, pth).equals(new))
    pth.write_text("")
    check("고정: 빈 파일 → 새 값", G.freeze_equity(new, pth).equals(new))
    pth.write_text("date,equity\n2026-03-02,9.0\n2026-03-03,8.0\n")
    out = G.freeze_equity(new, pth)
    check("고정: 지난 줄 유지 + 새 날짜만", list(out["equity"]) == [9.0, 8.0, 3.0] and list(out["date"]) == list(new["date"]), out)

print(f"\n{'전부 통과' if not fails else f'실패 {len(fails)}건'}")
sys.exit(1 if fails else 0)
