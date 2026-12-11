"""게이트 현금·총노출 한도 시험 (gate.gross_limit · cash_room_* · update_book · judge) — 가짜 시세, 인터넷·AI 없음.

사용법: python3 tests/gate_cash_test.py   (실패하면 종료 코드 1)
값은 시험용 자리 표시 숫자다. 실제 한도 값은 비공개 저장소 firm/gate_rules.yaml 에만 있다.
"""
import math
import os
import random
import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp(prefix="gatecash-"))   # 장부·설정 파일을 건드리지 않게 빈 폴더에서
sys.path.insert(0, str(ROOT / "scripts"))
sys.dont_write_bytecode = True
import gate as G  # noqa: E402

results = []


def case(name):
    def deco(fn):
        try:
            fn()
            results.append((name, True, ""))
        except Exception as e:  # noqa: BLE001
            results.append((name, False, f"{type(e).__name__}: {e}"))
        return fn
    return deco


IDX = pd.bdate_range("2026-01-01", periods=30)
FLAT = pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0, "Volume": 1e6}, index=IDX)
SIG = IDX[19].strftime("%Y-%m-%d")
BASE_RISK = {"risk_per_trade_pct": 0.5, "stop_atr": 1.5, "reward_risk": 2.0, "max_position_pct": 15}


def rules(**extra):
    return {"account_usd": 100000, "risk": dict(BASE_RISK, **extra)}


def book(*rows):
    return pd.DataFrame([{c: None for c in G.BOOK_COLS} | r for r in rows], columns=G.BOOK_COLS).astype(object)


def pendings(n, sig=SIG):
    return [{"id": f"p{k}", "ticker": f"T{k}", "signal_date": sig, "status": "pending"} for k in range(n)]


def px_for(tickers):
    return {t: FLAT for t in tickers} | {G.BENCH: FLAT}


@case("설정 없음 = 예전과 같음 (수량·진입 수 그대로, 현금 음수 허용)")
def _():
    b = G.update_book(book(*pendings(8)), px_for([f"T{k}" for k in range(8)]), rules(), 5)
    opened = b[b["entry_date"].notna()]
    assert len(opened) == 8 and set(opened["shares"]) == {150}, opened[["ticker", "shares"]]
    assert (opened["entry"] * opened["shares"]).sum() > 100000   # 한도가 없으면 계좌보다 많이 산다 (고치려는 문제)


@case("수량 축소: 매수 금액 합계가 현금 기준을 넘지 않음, 마지막 종목은 남은 만큼만")
def _():
    b = G.update_book(book(*pendings(8)), px_for([f"T{k}" for k in range(8)]), rules(max_gross_exposure_pct=100), 5)
    opened = b[b["entry_date"].notna()]
    cost = (opened["entry"] * opened["shares"]).sum()
    assert cost <= 100000 + 1e-6, cost
    assert list(opened["shares"])[:6] == [150] * 6, list(opened["shares"])
    assert list(opened["shares"])[6] == 100, list(opened["shares"])     # 여유 1만 달러 → 100주
    last = b.iloc[7]
    assert last["status"] == "closed" and last["exit_reason"] == "수량 0 (현금·총노출 한도)", dict(last)


@case("거절 방식: 여유를 넘는 종목은 통째로 빠짐")
def _():
    b = G.update_book(book(*pendings(8)), px_for([f"T{k}" for k in range(8)]),
                      rules(max_gross_exposure_pct=100, gross_exposure_over="reject"), 5)
    opened = b[b["entry_date"].notna()]
    assert len(opened) == 6 and set(opened["shares"]) == {150}
    assert set(b.iloc[6:]["exit_reason"]) == {"진입 거절 (현금·총노출 한도)"}


@case("비율 50: 현금의 절반까지만 삼")
def _():
    b = G.update_book(book(*pendings(8)), px_for([f"T{k}" for k in range(8)]), rules(max_gross_exposure_pct=50), 5)
    opened = b[b["entry_date"].notna()]
    assert abs((opened["entry"] * opened["shares"]).sum() - 50000) < 1e-6


@case("그날 청산될 보유 종목도 시가에는 사용 중으로 셈 (자리 미리 비우지 않음)")
def _():
    day = IDX[20]
    held = {"id": "h", "ticker": "H", "signal_date": IDX[9].strftime("%Y-%m-%d"), "status": "closed",
            "entry_date": IDX[10].strftime("%Y-%m-%d"), "entry": 100.0, "shares": 950, "risk_usd": 500,
            "exit_date": day.strftime("%Y-%m-%d"), "exit": 100.0, "pnl_usd": 0.0}
    room = G.cash_room_at_open(book(held), day, 100000, 1.0)
    assert abs(room - 5000) < 1e-6, room                     # 95,000 사용 중
    assert abs(G.cash_room_at_open(book(held), IDX[21], 100000, 1.0) - 100000) < 1e-6   # 다음 날엔 풀림
    lost = dict(held, exit_date=IDX[15].strftime("%Y-%m-%d"), pnl_usd=-3000.0, shares=10)
    assert abs(G.cash_room_at_open(book(lost), day, 100000, 1.0) - 97000) < 1e-6        # 확정 손실은 현금을 줄임


@case("이상한 설정은 멈춤 (현금 초과·숫자 아님·0·처리 방식 오타)")
def _():
    for bad in (150, 100.0001, 0, -5, True, "100", float("nan"), float("inf")):
        try:
            G.gross_limit(rules(max_gross_exposure_pct=bad))
        except ValueError:
            continue
        raise AssertionError(f"통과하면 안 됨: {bad!r}")
    try:
        G.gross_limit(rules(max_gross_exposure_pct=100, gross_exposure_over="ignore"))
        raise AssertionError("처리 방식 오타 통과")
    except ValueError:
        pass
    assert G.gross_limit(rules()) == (None, "")
    assert G.gross_limit(rules(max_gross_exposure_pct=100)) == (1.0, "shrink")


def judge_once(rl, approved, bk=None):
    full = {**rl, "compliance": {"max_data_age_days": 99, "min_price": 1, "min_dollar_volume_m": 0,
                                 "reentry_cooldown_days": 0, "restricted": []}}
    full["risk"] = dict(full["risk"], max_atr_pct=99, max_open_risk_pct=100, max_positions=99, max_per_sector=99)
    ks = {"halted": False, "reasons": [], "equity": 100000}
    m = {"sector": "X", "earnings": None}
    long = pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0, "Volume": 1e6},
                        index=pd.bdate_range(end=SIG, periods=40))
    return G.judge("NEW", SIG, long, m, bk if bk is not None else book(), full, 5, ks, approved, None)


@case("판정 단계: 오늘 먼저 통과한 계획 금액만큼 여유가 줄고, 축소 수량이 계획에 남음")
def _():
    approved = [{"ticker": f"A{k}", "sector": "Y", "risk_usd": 450, "cost": 15000.0} for k in range(6)]
    fails, _, plan = judge_once(rules(max_gross_exposure_pct=100), approved)
    assert not fails and plan["shares_plan"] == 100, (fails, plan)     # 여유 1만 달러 ÷ 100
    assert abs(plan["risk_usd"] - 100 * 3.0) < 1e-6, plan
    fails, _, _ = judge_once(rules(max_gross_exposure_pct=100, gross_exposure_over="reject"), approved)
    assert any(f.startswith("현금·총노출 한도 (계획") for f in fails), fails
    full = approved + [{"ticker": "A6", "sector": "Y", "risk_usd": 300, "cost": 10000.0}]
    fails, _, _ = judge_once(rules(max_gross_exposure_pct=100), full)
    assert any(f.startswith("현금·총노출 한도 (여유") for f in fails) and not any(f.startswith("수량 0") for f in fails), fails


@case("판정 단계: 계획 금액을 모르는 통과·진입 대기는 종목 한도 최대치로 셈 (보수적)")
def _():
    approved = [{"ticker": f"A{k}", "sector": "Y", "risk_usd": 450} for k in range(6)]   # cost 없음 (리허설 경로)
    fails, _, plan = judge_once(rules(max_gross_exposure_pct=100), approved)
    assert plan["shares_plan"] == 100, plan                            # 6 × 15,000 으로 셈
    pend = book(*pendings(6, sig=IDX[18].strftime("%Y-%m-%d")))
    fails, _, plan = judge_once(rules(max_gross_exposure_pct=100), [], pend)
    assert plan["shares_plan"] == 100, plan


@case("판정 단계: 설정 없으면 계획 수량 그대로 (예전과 같음)")
def _():
    approved = [{"ticker": f"A{k}", "sector": "Y", "risk_usd": 450, "cost": 15000.0} for k in range(7)]
    fails, _, plan = judge_once(rules(), approved)
    assert not fails and plan["shares_plan"] == 150, (fails, plan)


@case("무작위 합성 장부 60개: 한도 켜면 어느 날 시가에도 현금 ≥ 0, 끄면 음수가 생김")
def _():
    rnd = random.Random(20261211)
    neg_off = 0
    for seed in range(60):
        days = pd.bdate_range("2026-01-01", periods=60)
        tick = [f"S{k}" for k in range(12)]
        px = {}
        for t in tick:
            p, rows = 100.0, []
            for _ in days:
                o = p * (1 + rnd.uniform(-0.02, 0.02))
                c = o * (1 + rnd.uniform(-0.03, 0.03))
                rows.append({"Open": o, "High": max(o, c) * (1 + rnd.uniform(0, 0.01)),
                             "Low": min(o, c) * (1 - rnd.uniform(0, 0.01)), "Close": c, "Volume": 1e6})
                p = c
            px[t] = pd.DataFrame(rows, index=days)
        px[G.BENCH] = px[tick[0]]
        rows = [{"id": f"{t}-{k}", "ticker": t, "signal_date": days[19 + 3 * k].strftime("%Y-%m-%d"), "status": "pending"}
                for k in range(4) for t in rnd.sample(tick, rnd.randint(2, 5))]
        for on in (True, False):
            r = rules(max_gross_exposure_pct=100) if on else rules()
            r["risk"]["risk_per_trade_pct"] = rnd.choice([0.5, 1.0])
            b = G.update_book(book(*rows), px, r, 5)
            ent = b[b["entry_date"].notna()]
            for d in sorted(set(ent["entry_date"])):
                cash = 100000.0
                dd = pd.Timestamp(d)
                for _, x in b.iterrows():   # 독립 계산: 시작 자금 + 전에 확정된 손익 − 시가에 들고 있는 매수 금액
                    if pd.isna(x["entry_date"]):
                        continue
                    ed, xd = pd.Timestamp(x["entry_date"]), pd.to_datetime(x["exit_date"])
                    if pd.notna(xd) and xd < dd:
                        cash += float(x["pnl_usd"])
                    elif ed <= dd:
                        cash -= float(x["entry"]) * float(x["shares"])
                if on:
                    assert cash >= -1e-6, (seed, d, cash)
                elif cash < 0:
                    neg_off += 1
                    break
    assert neg_off > 0, "한도 없을 때 음수가 한 번도 없으면 시험이 문제를 재현 못 한 것"


@case("연구 장부(research/engine.py V1 방식)와 같은 수량 — 같은 날 진입 8건")
def _():
    sys.path.insert(0, str(ROOT / "scripts/research"))
    import engine as E
    r = rules(max_gross_exposure_pct=100)
    tick = [f"T{k}" for k in range(8)]
    b = G.update_book(book(*pendings(8)), px_for(tick), r, 5)
    rb = E.new_book()
    for k, t in enumerate(tick):
        rb["trades"].append(E.new_trade({"signal_date": SIG, "ticker": t, "entry_plan": 100.0, "stop_plan": 97.0,
                                         "shares_plan": 150, "risk_usd": 450}))
    E.step_book(rb, {"max_position_pct": None, "cash": "shrink"}, IDX[20], px_for(tick), r, 5)
    mine = [int(x) if pd.notna(x) else 0 for x in b["shares"]]
    theirs = [int(t["shares"]) for t in rb["trades"]]
    assert mine == theirs, (mine, theirs)


# ---- 분리 검증 (① 현금 초과 차단 / ② 종목 비중 / ③ 부서 가중치 는 따로 승인되므로 각각 단독으로 시험) ----
@case("분리 ① 현금 한도만 켜고 종목 비중은 그대로: 종목당 수량 불변, 합계만 묶임")
def _():
    n = 9
    off = G.update_book(book(*pendings(n)), px_for([f"T{k}" for k in range(n)]), rules(), 5)
    on = G.update_book(book(*pendings(n)), px_for([f"T{k}" for k in range(n)]), rules(max_gross_exposure_pct=100), 5)
    o1 = on[on["entry_date"].notna()]
    assert list(on["shares"])[:6] == list(off["shares"])[:6]           # 여유 안의 종목은 수량 같음
    assert (o1["entry"] * o1["shares"]).sum() <= 100000 + 1e-6


@case("분리 ② 종목 비중만 낮추고 현금 한도 없음: 종목당 상한만 바뀌고, 많이 들어오면 현금은 여전히 음수 가능")
def _():
    n = 9
    b = G.update_book(book(*pendings(n)), px_for([f"T{k}" for k in range(n)]), rules(max_position_pct=13), 5)
    o = b[b["entry_date"].notna()]
    assert len(o) == n and set(o["shares"]) == {130}, list(o["shares"])   # 100000×13%÷100 (자리 표시 값)
    assert (o["entry"] * o["shares"]).sum() > 100000                     # 비중만으로는 현금 초과를 못 막음 → ①이 따로 필요


@case("분리 ①+② 같이: 종목 상한과 현금 한도가 둘 다 지켜짐")
def _():
    n = 9
    b = G.update_book(book(*pendings(n)), px_for([f"T{k}" for k in range(n)]), rules(max_position_pct=13, max_gross_exposure_pct=100), 5)
    o = b[b["entry_date"].notna()]
    assert max(o["shares"]) <= 130 and (o["entry"] * o["shares"]).sum() <= 100000 + 1e-6, list(o["shares"])
    assert list(o["shares"]) == [130] * 7 + [90], list(o["shares"])      # 7×13,000 = 91,000 → 8번째 9,000, 9번째 취소


@case("분리 ③ 부서 가중치 0: 티켓이 안 만들어짐 (make_tickets) — 게이트 한도와 무관")
def _():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    cand = Path("desk/candidates")
    cand.mkdir(parents=True, exist_ok=True)
    d = (pd.Timestamp(datetime.now(ZoneInfo("America/New_York")).date()) - pd.offsets.BDay(1)).strftime("%Y-%m-%d")
    f = cand / "x.csv"
    f.write_text(f"date,dept,ticker,score\n{d},dept-a,AAA,5\n{d},dept-b,BBB,3\n", encoding="utf-8")
    try:
        base = {"min_composite": 0.0, "top_n": 5}
        sig, t = G.make_tickets(base | {"weight_dept-a": 1.0, "weight_dept-b": 1.0})
        assert sig == d and len(t) == 2, (sig, t)
        sig, t = G.make_tickets(base | {"weight_dept-a": 0.0, "weight_dept-b": 0.0})
        assert sig is None and t.empty, (sig, t)
    finally:
        f.unlink()


if __name__ == "__main__":
    ok = all(r[1] for r in results)
    for name, good, msg in results:
        print(("✅ " if good else "❌ ") + name + (f" — {msg}" if msg else ""))
    sys.exit(0 if ok else 1)
