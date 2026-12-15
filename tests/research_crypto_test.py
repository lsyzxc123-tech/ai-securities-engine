"""코인 신호 R-C1 백테스트(scripts/research/crypto_trend.py) 시험 — 가짜 시세만 (인터넷·AI 없음, 비용 $0).

  python tests/research_crypto_test.py
"""
import math
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "research"))
import crypto_trend as C  # noqa: E402

FAILS = []


def ok(c, name):
    print(("통과 " if c else "실패 ") + name)
    if not c:
        FAILS.append(name)


def frame(rows, start="2024-01-01"):
    """rows: (open, high, low, close, sma, atr). 지표를 직접 넣어 신호를 고정한다."""
    idx = pd.date_range(start, periods=len(rows), freq="D")
    return pd.DataFrame(rows, index=idx, columns=["Open", "High", "Low", "Close", "sma", "atr"])


COST = C.FEE + C.SLIP
END = "2024-12-31"

# 1) 다음 봉 시가 진입 + 같은 봉 손절·익절 둘 다 → 손절 먼저
#    0일 종가 100 > sma 90 → 1일 시가 100 진입, ATR 5 → 손절 90, 익절 120. 1일 고가 125·저가 85 둘 다 닿음
df = frame([
    (100, 101, 99, 100, 90, 5),
    (100, 125, 85, 100, 90, 5),
    (100, 101, 99, 100, 90, 5),
])
r = C.run_sleeve(df, "2024-01-02", END, 1, False)
t = r.trades[0]
ok(t.entry_date == "2024-01-02" and t.entry == 100, "다음 봉 시가 진입")
ok(t.reason == "손절" and t.exit == 90, "같은 봉 손절·익절 → 손절 먼저")
exp = (1 - COST) + (90 / 100 - 1) - (90 / 100) * COST
ok(abs(t.ret - (exp - 1)) < 1e-12, "손절 손익 = 가격 변화 − 진입·청산 비용")
# 손절 뒤 신호 그대로(롱) → 같은 방향 재진입 안 함
ok(len(r.trades) == 1 and r.exposure_days == 1, "손절 뒤 같은 방향 즉시 재진입 금지")

# 2) 갭 손절: 시가가 이미 손절가 아래 → 시가 체결
df = frame([
    (100, 101, 99, 100, 90, 5),
    (100, 101, 99, 100, 90, 5),
    (80, 82, 78, 81, 90, 5),
])
r = C.run_sleeve(df, "2024-01-02", END, 1, False)
ok(r.trades[0].reason == "손절(갭)" and r.trades[0].exit == 80, "갭 손절은 시가 체결")

# 3) 펀딩: 하루 보유마다 명목 × 0.03%
df = frame([
    (100, 101, 99, 100, 90, 5),
    (100, 101, 99, 100, 90, 5),
    (100, 101, 99, 100, 90, 5),
])
r = C.run_sleeve(df, "2024-01-02", "2024-01-03", 1, False)
# 진입 비용 + 2일 펀딩 + 기간 끝 청산 비용
exp = 1 - COST - 2 * C.FUNDING_DAY - COST
ok(abs(r.trades[0].ret - (exp - 1)) < 1e-12 and r.trades[0].reason == "기간 끝", "펀딩·기간 끝 청산 비용")

# 4) 신호 바뀜 → 다음 봉 시가 청산, H1 은 현금 / H2 는 숏 진입
df = frame([
    (100, 101, 99, 100, 90, 5),
    (100, 101, 99, 95, 98, 5),   # 종가 95 ≤ sma 98
    (96, 97, 95, 96, 98, 5),
])
r1 = C.run_sleeve(df, "2024-01-02", END, 1, False)
ok(r1.trades[0].reason == "신호 바뀜" and r1.trades[0].exit == 96 and len(r1.trades) == 1, "H1 신호 바뀜 → 시가 청산 뒤 현금")
r2 = C.run_sleeve(df, "2024-01-02", END, 1, True)
ok(len(r2.trades) == 2 and r2.trades[1].side == -1 and r2.trades[1].entry == 96, "H2 신호 바뀜 → 숏 진입")

# 5) 높은 배수 청산: 불리한 움직임이 청산선(1/L − MAINT)을 넘으면 증거금 전액 손실, 이후 0
df = frame([
    (100, 101, 99, 100, 90, 5),
    (100, 100.5, 98.4, 100, 90, 5),   # 저가 −1.6%
    (100, 101, 99, 100, 90, 5),
])
r = C.run_sleeve(df, "2024-01-02", END, 50, False)
ok(r.liquidations == 1 and r.trades[0].reason == "청산" and r.equity.iloc[-1] == 0.0, "높은 배수는 작은 하락에 청산")
r1x = C.run_sleeve(df, "2024-01-02", END, 1, False)
ok(r1x.liquidations == 0, "같은 움직임 1배는 청산 없음")

# 6) 손절이 청산보다 가까우면 손절 먼저
df = frame([
    (100, 101, 99, 100, 90, 5),
    (100, 101, 60, 70, 90, 5),
])
r = C.run_sleeve(df, "2024-01-02", END, 3, False)
ok(r.liquidations == 0 and r.trades[0].reason == "손절", "낮은 배수: 손절선이 먼저면 청산 아님")

# 7) 지표 계산: SMA·ATR 단순 평균
n = 60
raw = pd.DataFrame({"Open": [100.0] * n, "High": [102.0] * n, "Low": [98.0] * n,
                    "Close": [float(100 + i) for i in range(n)]},
                   index=pd.date_range("2024-01-01", periods=n, freq="D"))
ind = C.add_indicators(raw)
ok(math.isnan(ind["sma"].iloc[48]) and abs(ind["sma"].iloc[49] - sum(100 + i for i in range(50)) / 50) < 1e-9, "SMA50")
ok(not math.isnan(ind["atr"].iloc[14]) and math.isnan(ind["atr"].iloc[12]), "ATR14 시작 위치")

# 8) 지표 없는 날은 신호 없음 → 진입 안 함
df = frame([(100, 101, 99, 100, float("nan"), float("nan")), (100, 101, 99, 100, 90, 5)])
r = C.run_sleeve(df, "2024-01-02", END, 1, False)
ok(len(r.trades) == 0, "지표 없는 날 진입 안 함")

# 9) 판정: NaN 은 미충족, 기준 5개
bench = dict(total=0.5, cagr=0.2, mdd=-0.5, calmar=0.4)
good = dict(total=0.3, cagr=0.15, mdd=-0.2, calmar=0.75)
v = C.verdict(good, bench, dict(n=25, win=0.4, exp=0.01, payoff=2.0))
ok(len(v) == 5 and all(x for _, x in v), "판정 5개 모두 충족")
v = C.verdict(dict(good, calmar=float("nan")), bench, dict(n=25, win=0.4, exp=0.01, payoff=2.0))
ok(not v[1][1], "NaN = 미충족")
v = C.verdict(dict(good, mdd=-0.31), bench, dict(n=19, win=0.4, exp=0.01, payoff=2.0))
ok(not v[2][1] and not v[3][1], "MDD 비율 초과·거래 수 부족 미충족")

# 10) MDD 계산
eq = pd.Series([1.0, 1.2, 0.6, 0.9], index=pd.date_range("2024-01-01", periods=4))
ok(abs(C.metrics(eq)["mdd"] - (-0.5)) < 1e-12, "MDD = 고점 대비 −50%")

# 11) 홀드아웃은 --holdout-once 없으면 안 돈다
try:
    C.main(["--period", "holdout"])
    ok(False, "홀드아웃 확인 플래그 필요")
except SystemExit as e:
    ok("holdout-once" in str(e), "홀드아웃 확인 플래그 필요")

# 12) 사전 등록 값은 비공개 파일 그대로 읽힘 (공개 시험에 값을 적지 않는다)
import json  # noqa: E402
P = json.loads(C.PARAMS.read_text(encoding="utf-8"))
ok((C.SMA_N, C.ATR_N, C.STOP_ATR, C.TP_ATR, C.FEE, C.SLIP, C.FUNDING_DAY, C.MAINT, C.MDD_RATIO, C.MIN_TRADES) ==
   (P["sma_n"], P["atr_n"], P["stop_atr"], P["tp_atr"], P["fee"], P["slip"], P["funding_day"], P["maint"],
    P["mdd_ratio"], P["min_trades"]), "사전 등록 값 그대로 (비공개 파일)")
ok(C.PERIODS == {k: tuple(v) for k, v in P["periods"].items()} and C.LEVERAGES[0] == 1, "기간 그대로 · 판정은 1배")

# 13) 자료 점검: 멈춘 봉·큰 꼬리를 센다 (세기만 — 판정·자료는 그대로). 문턱 값이 없으면 큰 꼬리는 None (0 으로 치지 않음)
_idx = pd.date_range("2024-01-01", periods=8, freq="D")
_c = [100.0 + k for k in range(8)]
_q = pd.DataFrame({"Open": _c, "High": [x + 2 for x in _c], "Low": [x - 2 for x in _c], "Close": _c}, index=_idx)
_q.iloc[3] = [100, 100, 100, 100]          # 네 값이 같은 봉
_q.iloc[5] = _q.iloc[4]                    # 앞 봉과 똑같은 봉
_q.iloc[7, _q.columns.get_loc("Low")] = 60.0   # 가짜 꼬리
_dc = C.data_check(_q)
ok(_dc["stale_bars"] == 2 and _dc["range_outliers"] is None, "자료 점검: 멈춘 봉 2 · 문턱 없으면 큰 꼬리 None")
_dc = C.data_check(_q, dict(range_window=3, range_mult=5.0))
ok(_dc["range_outliers"] == 1 and _dc["missing_days"] == 0, "자료 점검: 큰 꼬리 1")
ok(C._load_qc(Path("없는_파일.json")) is None, "자료 점검 문턱 파일 없으면 건너뜀")
_md = C.to_md(dict(period=("2024-01-01", "2024-01-08"), data={"X": C.data_check(_q)}, bench={}, runs={},
                   bench_comb=dict(total=0.0, cagr=0.0, mdd=0.0, calmar=0.0)), "시험")
ok("멈춘 봉" in _md and "| 2 | N/A |" in _md, "보고서에 멈춘 봉·큰 꼬리 칸 (문턱 없으면 N/A)")

# 14) H3 (두 번째 사전 등록) 실행 방식: 손절·익절 없이 신호로만 청산, 진입 때 일부만 넣기. 값은 시험용 가짜 값
df = frame([
    (100, 101, 99, 100, 90, 5),
    (100, 125, 85, 110, 90, 5),     # 첫 등록이면 손절(90)에 닿는 날 — H3 는 그대로 보유
    (110, 111, 109, 110, 120, 5),   # 종가 < sma → 다음 날 시가 청산
    (110, 111, 109, 110, 120, 5),
])
half = pd.Series(0.5, index=df.index)
r3 = C.run_sleeve(df, "2024-01-02", END, 1, False, stops=False, frac=half)
ok(len(r3.trades) == 1 and r3.trades[0].reason == "신호 바뀜" and r3.trades[0].exit == 110, "H3: 손절·익절 없이 신호로만 청산")
_g = 1.1 - COST - 1.1 * COST - (110 / 100) * C.FUNDING_DAY * 2
ok(abs(r3.equity.iloc[-1] - (0.5 + 0.5 * _g)) < 1e-12, "H3: 절반만 넣으면 나머지는 현금 (비용·펀딩은 넣은 금액에만)")
r1 = C.run_sleeve(df, "2024-01-02", END, 1, False)
r1b = C.run_sleeve(df, "2024-01-02", END, 1, False, stops=True, frac=pd.Series(1.0, index=df.index))
ok(r1.trades[0].reason == "손절" and r1.equity.equals(r1b.equity), "기본값이면 첫 등록 동작 그대로 (비율 1 = 전액)")
nanf = pd.Series(float("nan"), index=df.index)
ok(len(C.run_sleeve(df, "2024-01-02", END, 1, False, stops=False, frac=nanf).trades) == 0, "H3: 비율 계산 못 하면 진입 안 함")
_c2 = dict(sma_n=3, vol_target=0.5, vol_window=3, vol_annualize_days=365.0, max_frac=1.0)
_px = pd.DataFrame({"Close": [100, 110, 99, 108.9, 98.01, 107.811]}, index=pd.date_range("2024-01-01", periods=6, freq="D"))
_f = C.entry_fraction(_px, _c2)
ok(_f.iloc[:3].isna().all() and 0 < _f.iloc[-1] < 1 and (C.entry_fraction(_px * 1.0, dict(_c2, vol_target=99.0)).dropna() == 1.0).all(),
   "H3: 변동성 클수록 덜 넣고 상한은 1, 자료 부족이면 NaN")
ok(C._load_c2(Path("없는_파일.json")) is None, "H3 값 파일 없으면 건너뜀")

print(f"\n실패 {len(FAILS)}건" if FAILS else "\n전부 통과")
sys.exit(1 if FAILS else 0)
