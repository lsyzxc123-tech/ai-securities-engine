"""기록용 병렬 장부(scripts/research/parallel_books.py) 시험 — 가짜 시세·자리 표시 값만 (인터넷·실제 장부·AI 없음).
사용법: python3 tests/research_parallel_test.py   (실패하면 종료 코드 1)
"""
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research"))
import parallel_books as P  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


RULES = yaml.safe_load((REPO / "firm/gate_rules.yaml").read_text(encoding="utf-8"))
DAYS = pd.bdate_range("2026-06-01", "2026-12-31")
PARAMS = {"hedge_ratio": 1.0, "official_from": "2026-11-26", "min_bundles": 3, "min_days": 5}   # 자리 표시 값 (실제 값 아님)


def frame(close, low=None):
    c = pd.Series(close, index=DAYS[: len(close)])
    lo = c * 0.99 if low is None else pd.Series(low, index=c.index)
    return pd.DataFrame({"Open": c.shift(1).fillna(c), "High": c * 1.01, "Low": lo, "Close": c})


def flat(n=len(DAYS), v=100.0):
    return np.full(n, v)


def log_for(px, items, sector=None):
    rows = []
    for d, t, dept in items:
        c = float(px[t]["Close"][pd.Timestamp(d)])
        rows.append({"signal_date": d, "ticker": t, "composite": 0.5, "depts": dept, "decision": "통과", "fails": "",
                     "warns": "", "sector": sector or f"S{t}", "earnings": "", "entry_plan": c, "stop_plan": c * 0.97,
                     "target_plan": c * 1.06, "shares_plan": 100, "risk_usd": 300, "atr_pct": 2, "rr": 2, "risk_scale": 1.0})
    return pd.DataFrame(rows)


d0 = "2026-11-02"
i0 = DAYS.get_loc(pd.Timestamp(d0))

# 1. NS: 하루 급락 뒤 회복 — 현행은 손절, NS 는 기한까지 보유
dip_low = flat() * 0.99
dip_low[i0 + 3] = 80.0                        # 진입 뒤 하루만 장중 급락
px = {"SPY": frame(flat(v=500.0)), "DIP": frame(flat(), dip_low)}
log = log_for(px, [(d0, "DIP", "a")])
base = P.run_book(P.BASE, log, px, RULES, 10)
ns = P.run_book(P.NS, log, px, RULES, 10, step=P.step_open_no_stop)
tb, tn = base["book"]["trades"][0], ns["book"]["trades"][0]
check("현행: 급락 날 손절", tb["reason"] == "손절")
check("NS: 손절 없이 보유 기한 만료", tn["reason"] == "보유기간 만료")
check("NS: 수량은 현행과 같음", tb["shares"] == tn["shares"] and tn["shares"] > 0)
check("NS: 손실이 현행보다 작음 (회복했으므로)", tn["pnl"] > tb["pnl"])
check("바뀐 묶음 1개", P.changed_bundles(base, ns, None) == 1)

# 2. H: 지수와 같이 빠지는 종목 — 헤지 뒤 낙폭이 작아짐
n = len(DAYS)
down = np.ones(n)
down[i0 + 2:] = np.cumprod(np.full(n - i0 - 2, 0.998))
px2 = {"SPY": frame(500.0 * down), "MKT": frame(100.0 * down, 100.0 * down * 0.999)}
log2 = log_for(px2, [(d0, "MKT", "a")])
b2 = P.run_book(P.BASE, log2, px2, RULES, 10)
hd = P.hedge_days(b2, px2, RULES, 1.0)
check("헤지 날짜 수 = 기준 날짜 수", len(hd) == len(b2["days"]) and len(hd) > 5)
check("지수 하락 구간: 헤지 손익 플러스", hd[-1]["hedge_pnl"] > 0)
check("헤지 뒤 자산 > 기준 자산", hd[-1]["equity"] > b2["days"][-1]["equity"])
check("헤지 비율 0 이면 기준과 같음", all(x["equity"] == y["equity"] for x, y in zip(P.hedge_days(b2, px2, RULES, 0.0), b2["days"])))
px3 = dict(px2)
px3["SPY"] = px2["SPY"].drop(px2["SPY"].index[i0 + 4])
hw = P.hedge_days(b2, px3, RULES, 1.0)
check("지수 일봉 빠진 날은 경고로 표시", any(x["px_warn"] for x in hw))

# 3. D: 부서 단독 장부
px4 = {"SPY": frame(flat(v=500.0)), "AAA": frame(flat()), "BBB": frame(flat()), "CCC": frame(flat())}
log4 = log_for(px4, [(d0, "AAA", "a"), (d0, "BBB", "b"), (d0, "CCC", "a, b")])
check("부서 목록", P.depts_in(log4) == ["a", "b"])
check("부서 줄 고르기 (같이 낸 줄은 양쪽)", list(P.dept_rows(log4, "a")["ticker"]) == ["AAA", "CCC"] and list(P.dept_rows(log4, "b")["ticker"]) == ["BBB", "CCC"])
da = P.run_book("D-a", P.dept_rows(log4, "a"), px4, RULES, 10, pol={})
check("단독 장부: 그 부서 티켓만 진입", sorted(t["ticker"] for t in da["book"]["trades"] if t["entry_date"]) == ["AAA", "CCC"])
log5 = log4.copy()
log5.loc[log5["ticker"] == "AAA", ["decision", "fails"]] = ["거절", "보유 종목 수 한도 (12/12)"]
d5 = P.run_book("D-a", P.dept_rows(log5, "a"), px4, RULES, 10, pol={})
check("단독 장부: 장부 상태 때문에 거절됐던 티켓은 다시 판정해 진입", "AAA" in [t["ticker"] for t in d5["book"]["trades"] if t["entry_date"]])
log6 = log4.copy()
log6.loc[log6["ticker"] == "AAA", ["decision", "fails"]] = ["거절", "금지 종목"]
d6 = P.run_book("D-a", P.dept_rows(log6, "a"), px4, RULES, 10, pol={})
check("단독 장부: 장부와 무관한 거절 사유는 그대로 거절", "AAA" not in [t["ticker"] for t in d6["book"]["trades"]])
check("빈 로그 → 빈 장부", P.run_book("D-x", P.dept_rows(log4, "x"), px4, RULES, 10, pol={})["days"] == [])

# 4. 끝까지·표시 문구
out = P.compare(log4, px4, RULES, 10, PARAMS)
check("장부 5개 (기준·NS·H·부서 2)", set(out) == {P.BASE, P.NS, P.H, "D-a", "D-b"})
check("공식 시작일 뒤 신호 0 → 표본 부족", all(o["note"].startswith("표본 부족") for o in out.values()))
check("NS: 바뀐 묶음 모자라면 증명 안 됨", out[P.NS]["verdict"].startswith("증명 안 됨"))
md = P.render(out, "2026-12-31")
check("결과 문서: 제목·사전 등록·판정 권한 없음", "병렬 장부" in md and "R-023-1" in md and "판정 권한 없음" in md)

# 5. 사전 등록 값 읽기
with tempfile.TemporaryDirectory() as td:
    ok = Path(td) / "ok.json"
    ok.write_text(json.dumps(PARAMS), encoding="utf-8")
    check("값 파일 읽기", P.load_params(ok)["hedge_ratio"] == 1.0)
    bad = Path(td) / "bad.json"
    bad.write_text(json.dumps({"hedge_ratio": 1.0}), encoding="utf-8")
    codes = []
    for path in (bad, Path(td) / "none.json"):
        try:
            P.load_params(path)
            codes.append(0)
        except SystemExit as e:
            codes.append(e.code)
    check("키 없음·파일 없음 → 종료 코드 78 (기본값으로 돌지 않음)", codes == [P.EXIT_CODE, P.EXIT_CODE])

print(f"\n실패 {len(fails)}건" if fails else "\n전부 통과")
sys.exit(1 if fails else 0)
