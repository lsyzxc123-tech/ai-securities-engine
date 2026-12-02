"""연구용 도구 4종 시험 — 가짜 시세만 쓰고 인터넷·실제 장부는 건드리지 않는다.

확인하는 것: V0 대조(게이트 실제 코드와 같은 결과), 재현성, 날짜 확정 규칙(지난 날짜는 다시 계산 안 함), 대안 규칙, 거절 추적, MAE/MFE, 상관.
사용법: python3 tests/research_test.py   (실패하면 종료 코드 1)
"""
import copy
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research"))
os.chdir(tempfile.mkdtemp(prefix="rs-"))
Path("firm").mkdir()
for f in ["gate_rules.yaml", "tunable.yaml"]:   # 실제 규칙 파일 사본 (읽기만)
    shutil.copy(REPO / "firm" / f, Path("firm") / f)
import corr as C  # noqa: E402
import engine as E  # noqa: E402
import report as R  # noqa: E402
import run as RUN  # noqa: E402

G = E.G
RULES = yaml.safe_load(Path("firm/gate_rules.yaml").read_text(encoding="utf-8"))
HOLD = int(yaml.safe_load(Path("firm/tunable.yaml").read_text(encoding="utf-8"))["holding_days"])
ACCT = float(RULES["account_usd"])
fails = []


def check(name, ok, msg=""):
    print(("통과" if ok else "실패"), name, msg if not ok else "")
    if not ok:
        fails.append(name)


# ---------- 가짜 시세·게이트 로그 ----------
IDX = pd.bdate_range("2025-08-01", "2026-12-04")
SECT = {"AAA": "Technology", "BBB": "Technology", "CCC": "Energy", "DDD": "Energy", "EEE": "Healthcare", "FFF": "Utilities",
        "GGG": "Industrials", "HHH": "Technology", "III": "Technology", "JJJ": "Real Estate", "KKK": "Financial Services"}


def make_px(seed=7):
    rng = np.random.default_rng(seed)
    px = {}
    for i, t in enumerate(["SPY"] + list(SECT) + sorted(set(C.SECTOR_ETF.values()))):
        vol = 0.012 if t == "SPY" or t.startswith("XL") else 0.02 + 0.004 * (i % 4)
        c = (60 + 40 * i) * np.exp(np.cumsum(rng.normal(0.0002, vol, len(IDX))))
        o = c * (1 + rng.normal(0, 0.004, len(IDX)))
        px[t] = pd.DataFrame({"Open": o, "High": np.maximum(o, c) * (1 + rng.uniform(0, 0.012, len(IDX))),
                              "Low": np.minimum(o, c) * (1 - rng.uniform(0, 0.012, len(IDX))), "Close": c, "Volume": 1e6}, index=IDX)
    return px


def upto(px, day):
    return {t: df[df.index <= day] for t, df in px.items()}


def gate_sim(px, days, picks):
    """게이트 실제 코드(update_book·equity_curve·judge)로 하루씩 돌린 '실제 장부'와 게이트 로그를 만든다."""
    book, log, eq = G.load_book(), [], pd.DataFrame()
    for day in days:
        ds = day.strftime("%Y-%m-%d")
        p = upto(px, day)
        book = G.update_book(book, p, RULES, HOLD)
        eq = G.equity_curve(book, p, ACCT) if book["entry_date"].notna().any() else pd.DataFrame()
        ks = G.kill_switch(eq, RULES)
        approved, pend = [], []
        for t in picks.get(ds, []):
            m = {"sector": SECT[t], "earnings": day.date() + pd.Timedelta(days=90), "veto": None}
            fl, wn, plan = G.judge(t, ds, p[t], m, book, RULES, HOLD, ks, approved, {"state": "normal", "scale": 1.0})
            log.append({"signal_date": ds, "ticker": t, "composite": 0.5, "depts": "x", "decision": "통과" if not fl else "거절",
                        "fails": " | ".join(fl), "warns": "", "sector": SECT[t], "earnings": None, **plan})
            if not fl:
                approved.append({"ticker": t, "sector": SECT[t], "risk_usd": plan["risk_usd"]})
                pend.append({c: None for c in G.BOOK_COLS} | {"id": f"{ds}-{t}", "ticker": t, "sector": SECT[t], "signal_date": ds,
                                                             "status": "pending", "risk_usd": plan["risk_usd"], "risk_scale": 1.0})
        if pend:
            book = pd.concat([book, pd.DataFrame(pend, columns=G.BOOK_COLS)], ignore_index=True).astype(object)
    return book, pd.DataFrame(log), dict(zip(eq["date"], eq["equity"].astype(float)))


PX = make_px()
DAYS = IDX[(IDX >= "2026-11-10") & (IDX <= "2026-12-01")]
names = list(SECT)
PICKS = {d.strftime("%Y-%m-%d"): [names[(i * 3 + j) % len(names)] for j in range(5)] for i, d in enumerate(DAYS[:-1])}
BOOK, LOG, LEDGER = gate_sim(PX, DAYS, PICKS)


def run_until(state, day, px=PX, ledger=LEDGER, log=LOG):
    led = {d: v for d, v in ledger.items() if d <= day.strftime("%Y-%m-%d")}
    lg = log[log["signal_date"] <= day.strftime("%Y-%m-%d")]
    return RUN.process(state, lg, led, upto(px, day), RULES, HOLD, "2026-01-01T00:00:00Z")


# ---------- 1. V0 대조: 게이트 실제 코드와 같은 결과 ----------
S = RUN.new_state()
OUT = run_until(S, DAYS[-1])
v0 = [r for r in OUT["daily"] if r["book"] == "V0"]
check("V0: 처리한 날짜 수 = 실제 장부 날짜 수", len(v0) == len(LEDGER) and len(v0) > 10, f"{len(v0)} vs {len(LEDGER)}")
check("V0: 모든 날 자산이 게이트 장부와 같음 (차이 0.001%p 미만)", all(abs(r["diff_pp"]) < 0.001 for r in v0), max(abs(r["diff_pp"]) for r in v0))
check("V0: 모든 날 통과 표시", all(r["v0_ok"] for r in OUT["daily"]))
bk = {r["id"]: r for _, r in BOOK.iterrows()}
mine = {t["id"]: t for t in S["books"]["V0"]["trades"]}
same = len(bk) == len(mine) and len(bk) >= 8
for i, r in bk.items():
    t = mine.get(i)
    if t is None:
        same = False
    elif pd.notna(r["entry_date"]):
        same &= (t["entry_date"] == r["entry_date"] and abs(t["entry"] - float(r["entry"])) < 1e-6 and abs(t["stop"] - float(r["stop"])) < 1e-6
                 and t["shares"] == int(r["shares"]) and (t["exit_date"] or None) == (r["exit_date"] if pd.notna(r["exit_date"]) else None))
        if pd.notna(r["exit_date"]):
            same &= abs(t["pnl"] - float(r["pnl_usd"])) < 0.011 and t["reason"] == r["exit_reason"]
check("V0: 거래별 매수가·손절가·주식 수·청산이 게이트 장부와 같음", bool(same))
closed = [t for t in mine.values() if t["status"] == "closed"]
check("시험 자료에 손절·청산·거절이 충분히 있음", len(closed) >= 3 and (LOG["decision"] == "거절").sum() >= 5, f"{len(closed)}")
dec = [d for d in OUT["decisions"] if d["book"] == "V0"]
check("V0: 엔진의 재판정이 게이트 판정과 전부 같음", all(d["rejudge_same"] for d in dec) and len(dec) == len(LOG),
      [(d["signal_date"], d["ticker"]) for d in dec if not d["rejudge_same"]])

# ---------- 2. 재현성 ----------
S2 = RUN.new_state()
o2 = run_until(S2, DAYS[-1])
check("재현성: 같은 입력이면 상태·결과가 완전히 같음", json.dumps(S, sort_keys=True) == json.dumps(S2, sort_keys=True) and OUT == o2)
S3, parts = RUN.new_state(), {k: [] for k in ("daily", "decisions", "rej_daily", "stops", "corr")}
for cut in (DAYS[4], DAYS[9], DAYS[-1]):
    S3 = json.loads(json.dumps(S3))   # 파일에 저장했다 다시 읽는 것과 같게
    o3 = run_until(S3, cut)
    for k in parts:
        parts[k] += o3[k]
strip = lambda rows: [{k: v for k, v in r.items() if k != "mode"} for r in rows]
check("재현성: 나눠서 실행해도(상태 이어받기) 한 번에 실행한 것과 같음",
      all(strip(parts[k]) == strip(OUT[k]) for k in parts) and S3["books"] == json.loads(json.dumps(S["books"])) and S3["rej"]["book"] == json.loads(json.dumps(S["rej"]["book"]))
      and strip(S3["rej"]["signals"]) == strip(S["rej"]["signals"]))
check("구분 표시: 처음 실행분은 backfill, 그 뒤 마지막 날은 daily, 사이 날짜는 catchup",
      {r["mode"] for r in parts["daily"] if r["date"] <= DAYS[4].strftime("%Y-%m-%d")} == {"backfill"}
      and parts["daily"][-1]["mode"] == "daily" and S3["backfill_end"] == DAYS[4].strftime("%Y-%m-%d")
      and any(r["mode"] == "catchup" for r in parts["daily"]))
o4 = run_until(S3, DAYS[-1])
check("다시 실행해도 새 날짜가 없으면 아무것도 추가하지 않음", not o4["days"] and not o4["daily"] and not o4["decisions"])

# ---------- 3. 날짜 확정 규칙: 지난 날짜 시세가 바뀌어도 지난 결과는 그대로 ----------
tmp = Path("d1")
SA = RUN.new_state()
oa = run_until(SA, DAYS[9])
RUN.save(SA, oa, {"run_utc": "a"}, tmp)
before = {p.name: p.read_bytes() for p in tmp.glob("*") if p.name in ("books_daily.csv", "decisions.csv", "rejected_daily.csv", "stops_cluster.csv", "corr_daily.jsonl")}
closed_before = {t["id"]: copy.deepcopy(t) for b in SA["books"].values() for t in b["trades"] if t["status"] == "closed"}
PX2 = {t: df.copy() for t, df in PX.items()}
for t in PX2:
    PX2[t].loc[PX2[t].index <= DAYS[9], ["Open", "High", "Low", "Close"]] *= 0.9   # 지난 날짜 시세를 통째로 바꿈
SA = json.loads((tmp / "state.json").read_text(encoding="utf-8"))
ob = run_until(SA, DAYS[10], px=PX2)
RUN.save(SA, ob, {"run_utc": "b"}, tmp)
check("날짜 확정: 새 날짜 하루만 처리", ob["days"] == [DAYS[10].strftime("%Y-%m-%d")])
check("날짜 확정: 날짜별 파일은 뒤에 덧붙이기만 함 (앞부분 그대로)", all((tmp / n).read_bytes().startswith(b) for n, b in before.items()) and len(before) >= 4)
check("날짜 확정: 청산이 끝난 거래는 바뀌지 않음",
      all(next(t for b in SA["books"].values() for t in b["trades"] if t["id"] == i and t["status"] == "closed" and t["exit_date"] == c["exit_date"]
               and t["pnl"] == c["pnl"]) is not None for i, c in closed_before.items()))

# ---------- 4. V0 가 실제 장부와 다르면 무효 표시 / 멈춤 조건 ----------
bad_day = DAYS[6].strftime("%Y-%m-%d")
SB = RUN.new_state()
obad = run_until(SB, DAYS[8], ledger=LEDGER | {bad_day: LEDGER[bad_day] + 250.0})
check("V0 차이가 0.1%p 를 넘은 날은 모든 장부가 무효 표시", {r["v0_ok"] for r in obad["daily"] if r["date"] == bad_day} == {False}
      and all(r["v0_ok"] for r in obad["daily"] if r["date"] != bad_day))
SC = RUN.new_state()
oc = RUN.process(SC, LOG, {d: v for d, v in LEDGER.items() if d <= DAYS[5].strftime("%Y-%m-%d")}, PX, RULES, HOLD, "x")
check("실제 장부에 없는 날짜는 처리하지 않고 멈춤", SC["last_date"] == DAYS[5].strftime("%Y-%m-%d") and "자산 줄" in oc["blocked"])
SD = RUN.new_state()
run_until(SD, DAYS[5])
held = next(t["ticker"] for t in SD["books"]["V0"]["trades"] if t["status"] == "open")
PX3 = dict(PX) | {held: PX[held][PX[held].index <= DAYS[5]]}
od = run_until(SD, DAYS[7], px=PX3)
check("보유 종목의 일봉이 아직 없으면 추정하지 않고 멈춤", not od["days"] and held in od["blocked"])

# ---------- 5. 대안 규칙 ----------
for name in ("V1", "V2", "V3"):
    ent = [t for t in S["books"][name]["trades"] if t["entry_date"]]
    eqs = dict(S["books"][name]["equity"])
    ok = True
    for t in ent:
        prev = [e for d, e in S["books"][name]["equity"] if d < t["entry_date"]]
        ok &= t["entry"] * t["shares"] <= (prev[-1] if prev else ACCT) * 0.12 + 1e-6
    check(f"{name}: 모든 진입의 매수 금액 ≤ 진입 전날 평가액의 12%", ok and len(ent) >= 5)
check("V1·V3: 현금이 한 번도 음수가 아님", S["books"]["V1"]["cash_min"] >= -1e-6 and S["books"]["V3"]["cash_min"] >= -1e-6,
      (S["books"]["V1"]["cash_min"], S["books"]["V3"]["cash_min"]))
check("V3: 진입 단계에서 수량을 줄이지 않음 (규칙 수량 그대로이거나 진입 안 함)",
      all(t["shares"] == t["rule_shares"] for t in S["books"]["V3"]["trades"] if t["entry_date"]))
for name in E.POLICIES:
    b = S["books"][name]
    check(f"{name}: 자산 = 시작 자산 + 거래별 손익 합 (차이 분해가 정확히 맞음)", abs(b["equity"][-1][1] - (ACCT + sum(E.pnl_of(t) for t in b["trades"]))) < 0.011)

# 현금 한도 단위 시험: 현금이 모자라면 V1 은 줄이고 V3 은 거절
day = DAYS[3]
row = {"signal_date": DAYS[2].strftime("%Y-%m-%d"), "ticker": "AAA", "sector": "Technology", "entry_plan": 100.0, "stop_plan": 95.0,
       "shares_plan": 100, "risk_usd": 500.0, "risk_scale": 1.0}
ta, tb, tc = E.new_trade(row), E.new_trade(row), E.new_trade(row)
fill = float(PX["AAA"].loc[day, "Open"]) * (1 + G.slip_on(RULES, day))
E.enter(ta, day, PX["AAA"], RULES, ACCT, 12.0)
E.enter(tb, day, PX["AAA"], RULES, ACCT, 12.0, cash_avail=fill * 3.5, cash_mode="shrink")
E.enter(tc, day, PX["AAA"], RULES, ACCT, 12.0, cash_avail=fill * 3.5, cash_mode="reject")
check("현금 한도: 축소는 남은 현금만큼(3주), 거절은 진입 안 함", ta["shares"] > 3 and tb["shares"] == 3 and tc["status"] == "cancelled" and "현금" in tc["reason"],
      (ta["shares"], tb["shares"], tc["status"]))
check("진입가 = 다음 거래일 시가 + 비용, 손절가 = 시가 − 1.5 ATR (게이트 값 사용)",
      abs(ta["entry"] - round(fill, 4)) < 1e-9
      and abs(ta["stop"] - round(float(PX["AAA"].loc[day, "Open"]) - 1.5 * G.atr(PX["AAA"][PX["AAA"].index <= DAYS[2]]), 4)) < 1e-9)

# ---------- 6. 거절 종목 추적 ----------
sig = {s["id"]: s for s in S["rej"]["signals"]}
rej_log = LOG[LOG["decision"] == "거절"]
check("거절 신호를 모두 모음", len(sig) == len(rej_log))
dup = [s for s in sig.values() if "중복" in s["cats"]]
vt = {t["id"] for t in S["rej"]["book"]["trades"]}
check("중복 거절은 가상 진입에서 빼고 건수만 셈", len(dup) >= 1 and all(s["id"] not in vt and s["virtual"].startswith("제외") for s in dup))
check("중복이 아닌 거절은 가상 진입", all((s["id"] in vt) == ("중복" not in s["cats"]) for s in sig.values()))
t0 = next(t for t in S["rej"]["book"]["trades"] if t["entry_date"])
nxt = PX[t0["ticker"]].index[PX[t0["ticker"]].index > pd.Timestamp(t0["signal"])][0]
check("가상 진입은 신호 다음 거래일 시가", t0["entry_date"] == nxt.strftime("%Y-%m-%d")
      and abs(t0["entry"] - round(float(PX[t0["ticker"]].loc[nxt, "Open"]) * (1 + G.slip_on(RULES, nxt)), 4)) < 1e-9)
check("사유 분류", E.categories("이미 보유·진입 대기 중 (중복) | 총 노출 위험 6.10% > 6.0% | 보유 종목 수 한도 (12/12) | 섹터 쏠림 (Utilities 3/3)")
      == ["중복", "총 위험 한도", "종목 수 한도", "섹터 쏠림"] and E.categories("변동성 과다 (ATR 8.2% > 8.0%)") == ["변동성 과다"] and E.categories("처음 보는 사유") == ["기타"])
check("가상 진입 매일 기록 (날짜·손익·R)", len(OUT["rej_daily"]) > 5 and all(r["date"] and r["r"] != "" for r in OUT["rej_daily"]))

# ---------- 7. MAE/MFE ----------
def tr(entry=100.0, stop=95.0, target=110.0):
    t = E.new_trade({"signal_date": "2026-11-10", "ticker": "T", "entry_plan": 100, "stop_plan": 95, "risk_scale": 1.0})
    t.update(status="open", entry_date="2026-11-11", entry=entry, stop=stop, target=target, per=entry - stop, shares=10, risk_usd=50.0)
    return t


bar = lambda o, h, l, c: pd.Series({"Open": o, "High": h, "Low": l, "Close": c})
t = tr()
E.step_open(t, pd.Timestamp("2026-11-11"), bar(100, 104, 98, 103), RULES, HOLD)
E.step_open(t, pd.Timestamp("2026-11-12"), bar(103, 106, 96, 97), RULES, HOLD)
x = E.excursions(t)
check("MAE/MFE: 보유 중 — 저가·고가 기준, R 과 %, 날짜", x["mae_r"] == -0.8 and x["mae_pct"] == -4.0 and t["mae_date"] == "2026-11-12"
      and x["mfe_r"] == 1.2 and x["mfe_pct"] == 6.0 and t["mfe_date"] == "2026-11-12" and x["giveback_r"] is None, x)
E.step_open(t, pd.Timestamp("2026-11-13"), bar(97, 112, 94, 100), RULES, HOLD)
x = E.excursions(t)
check("같은 날 손절·목표 모두 닿으면 순서 불명 표시 + 손절 처리", t["both_hit"] == "2026-11-13" and t["reason"] == "손절" and t["status"] == "closed")
check("손절일의 고가는 MFE 에 넣지 않음, MAE 는 손절가까지", x["mfe_r"] == 1.2 and x["mae_r"] == -1.0 and t["mae_date"] == "2026-11-13", x)
check("청산 건: MFE 대비 반납폭", x["giveback_r"] == round((106 - t["exit"]) / 5, 2) and x["exit_r"] == round((t["exit"] - 100) / 5, 2), x)
t = tr()
E.step_open(t, pd.Timestamp("2026-11-11"), bar(100, 101, 99, 100), RULES, HOLD)
E.step_open(t, pd.Timestamp("2026-11-12"), bar(112, 115, 108, 111), RULES, HOLD)
x = E.excursions(t)
check("갭 상승 익절: 시가에 청산, 익절일 저가는 MAE 에 넣지 않음", t["reason"] == "익절" and x["mfe_r"] == 2.4 and x["mae_r"] == -0.2 and t["both_hit"] is None, x)

# ---------- 8. 동시 손절·상관 ----------
days = IDX[-80:]
base = pd.Series(np.random.default_rng(1).normal(0, 0.01, len(days)), index=days)
mk = lambda r: pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 100 * (1 + r).cumprod(), "Volume": 1.0}, index=days)
noise = lambda s: pd.Series(np.random.default_rng(s).normal(0, 0.01, len(days)), index=days)
cp = {"SPY": mk(base), "A": mk(base * 2 + noise(2) * 0.2), "B": mk(base * 2 + noise(3) * 0.2), "Z": mk(noise(4)), "NEW": mk(noise(5)).iloc[-20:]}
held = [{"ticker": "A", "sector": "Technology"}, {"ticker": "B", "sector": "Energy"}, {"ticker": "Z", "sector": "Energy"}, {"ticker": "NEW", "sector": "Utilities"}]
h = C.holdings(days[-1], held, cp, 3)
check("상관: 0.7 이상 쌍과 섹터가 다른 묶음 표시", [(p["a"], p["b"]) for p in h["high_pairs"]] == [("A", "B")] and h["high_pairs"][0]["cross_sector"]
      and len(h["clusters"]) == 1 and h["clusters"][0]["cross_sector"] and "못 막음" in h["clusters"][0]["sector_limit_verdict"], h["high_pairs"])
check("상관: 60거래일치가 없는 종목은 N/A (보간 없음)", h["na"] == ["NEW"] and "NEW" not in h["matrix"])
ev = C.multi_stop(days[-1], [{"ticker": "A", "sector": "Technology", "pnl": -500.0}, {"ticker": "B", "sector": "Energy", "pnl": -480.0}], cp, 3)
check("동시 손절: 직전 60거래일(전날까지) 상관·베타·섹터 한도 판정", ev["window"].endswith(days[-2].strftime("%Y-%m-%d")) and ev["pairs"][0]["corr"] >= 0.7
      and 1.5 < ev["tickers"][0]["beta"] < 2.5 and ev["sector_limit_verdict"].startswith("못 막음") and ev["spy_ret_pct"] is not None, ev)
n_stop_days = pd.Series([t["exit_date"] for t in S["books"]["V0"]["trades"] if t["reason"] == "손절"]).value_counts()
check("동시 손절일 기록 수 = V0 에서 2건 이상 손절된 날 수", len({r["date"] for r in OUT["stops"]}) == int((n_stop_days >= 2).sum()))

# ---------- 9. 저장·보고서 ----------
out_dir = Path("d2")
RUN.save(S, OUT, {"run_utc": "2026-12-01T22:00:00Z", "px_start": "2025-08-01", "px_end_exclusive": "2026-12-02", "spy_first": "2025-08-01",
                  "spy_last": "2026-12-01", "n_tickers": 20, "lost": "", "cut_unsettled": 0, "first_day": "a", "last_day": "b", "days": len(OUT["days"]),
                  "blocked": "", "seconds": 1.0}, out_dir)
text = R.build(out_dir, S, RULES)
last_day = DAYS[-1].strftime("%Y-%m-%d")
check("보고서: 맨 위에 기준 날짜와 요약 5줄", f"기준 날짜: {last_day}" in text.split("## 요약")[0] and all(f"\n{i}. **" in text for i in range(1, 6)))
check("보고서: 표본이 적으면 '표본 부족'", "표본 부족" in text and "거절이 이득" not in text and "거절이 손해" not in text)
check("보고서: 시세 요청 start/end 와 과거 재계산·매일 추가 구분", "end=2026-12-02" in text and "포함되지 않음" in text and "과거 재계산" in text)
tr_csv = pd.read_csv(out_dir / "trades.csv")
check("자료: 거래 목록에 모든 장부와 MAE/MFE 칸", set(tr_csv["book"]) == {"V0", "V1", "V2", "V3", "REJ"} and {"mae_r", "mfe_r", "giveback_r", "asof"} <= set(tr_csv.columns))
check("빈 상태에서도 보고서가 만들어짐", "아직 처리한 날짜가 없다" in R.build(Path("없음"), RUN.new_state(), RULES))

# ---------- 10. 지킬 것: AI 호출 없음, 게이트·장부 파일에 쓰지 않음 ----------
src = "".join(p.read_text(encoding="utf-8") for p in (REPO / "scripts" / "research").glob("*.py"))
check("AI 호출 코드 없음", "anthropic" not in src and "import llm" not in src)
check("쓰는 곳은 data/research·docs/research 뿐", "ledger/" not in src.replace("ledger/gate_log.csv", "").replace("ledger/shadow_equity.csv", "")
      and "to_csv(G." not in src and "write_text" in src)

print(f"\n{'전부 통과' if not fails else '실패 ' + str(len(fails)) + '건: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
