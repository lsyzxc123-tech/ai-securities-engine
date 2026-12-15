"""코인 신호 섀도 연구 R-C1 백테스트 (읽기 전용 연구 도구, 주문·거래소 API 없음).

사전 등록 값(기간·지표·비용·판정 기준)은 비공개 저장소 research/params/R-C1-1.json 에서 읽는다 (공개 코드에 값을 두지 않음).
그 파일은 사전 등록 문서 그대로이며 바꾸지 않는다. 파일이 없으면 멈춘다.

  python scripts/research/crypto_trend.py --period research
  python scripts/research/crypto_trend.py --period holdout --holdout-once   # 공식 판정, 딱 1번 (잠금 파일 생김)

자료: yfinance 일봉 BTC-USD·ETH-USD (키 없음). 가짜 시세로 시험: tests/research_crypto_test.py
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
# 홀드아웃 1회 잠금: 결과 보고서가 main 에 있으면 다시 안 돈다 (워크플로는 읽기 권한만이라 보고서는 사람이 옮겨 커밋)
HOLDOUT_REPORT_GLOB = "코인신호_R-C1_홀드아웃*.md"

PARAMS = ROOT / "research" / "params" / "R-C1-1.json"
PARAMS_C2 = ROOT / "research" / "params" / "R-C2-1.json"            # 두 번째 사전 등록 (없으면 그 가설은 건너뜀)
QC_PARAMS = ROOT / "research" / "params" / "crypto_dataqc.json"   # 자료 점검 문턱 (보고용, 없어도 됨)


def _load_params(path: Path = PARAMS) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        sys.exit(f"사전 등록 값 파일을 못 읽음: {path.name} ({type(e).__name__}) — 비공개 저장소 위에서 돌려야 함")


_P = _load_params()
# ── 사전 등록 고정 값 (값은 비공개 파일) ──
SMA_N = int(_P["sma_n"])
ATR_N = int(_P["atr_n"])
STOP_ATR = float(_P["stop_atr"])
TP_ATR = float(_P["tp_atr"])
FEE = float(_P["fee"])                  # 매수·매도 각
SLIP = float(_P["slip"])                # 매수·매도 각
FUNDING_DAY = float(_P["funding_day"])  # 롱·숏 모두 냄, 명목 금액 기준
MAINT = float(_P["maint"])              # 청산 모형: 불리한 움직임 ≥ 1/L − MAINT
TICKERS = tuple(_P["tickers"])
LEVERAGES = tuple(_P["leverages"])      # 첫 값만 판정, 나머지는 기록용
PERIODS = {k: tuple(v) for k, v in _P["periods"].items()}
DATA_START = _P["data_start"]
MDD_RATIO = float(_P["mdd_ratio"])
MIN_TRADES = int(_P["min_trades"])


def _load_c2(path: Path | None = None) -> dict | None:
    """두 번째 사전 등록(H3) 값. 파일이 없으면 None (가설을 건너뜀). 있는데 못 읽으면 멈춘다 — 조용히 빼지 않는다."""
    path = path or PARAMS_C2
    if not path.exists():
        return None
    try:
        q = json.loads(path.read_text(encoding="utf-8"))
        return dict(sma_n=int(q["sma_n"]), vol_target=float(q["vol_target"]), vol_window=int(q["vol_window"]),
                    vol_annualize_days=float(q["vol_annualize_days"]), max_frac=float(q["max_frac"]),
                    fee=float(q["fee"]), slip=float(q["slip"]), funding_day=float(q["funding_day"]),
                    periods={k: tuple(v) for k, v in q["periods"].items()},
                    mdd_ratio=float(q["mdd_ratio"]), min_trades=int(q["min_trades"]))
    except (OSError, ValueError, KeyError, TypeError) as e:
        sys.exit(f"사전 등록 값 파일을 못 읽음: {path.name} ({type(e).__name__})")


def c2_same_terms(c2: dict) -> bool:
    """H3 는 첫 등록과 같은 비용·기간·판정 기준으로만 비교한다. 다르면 돌리지 않는다."""
    return (c2["fee"], c2["slip"], c2["funding_day"], c2["mdd_ratio"], c2["min_trades"], c2["periods"]) == \
           (FEE, SLIP, FUNDING_DAY, MDD_RATIO, MIN_TRADES, PERIODS)


def entry_fraction(df: pd.DataFrame, c2: dict) -> pd.Series:
    """진입 때 자산 중 넣는 비율 = min(상한, 목표 변동성 ÷ 최근 실현 변동성). 계산 못 하는 날은 NaN (진입 안 함)."""
    vol = df["Close"].pct_change().rolling(c2["vol_window"]).std() * math.sqrt(c2["vol_annualize_days"])
    return (c2["vol_target"] / vol).clip(upper=c2["max_frac"])


def add_indicators(df: pd.DataFrame, sma_n: int | None = None) -> pd.DataFrame:
    """SMA(SMA_N) 종가, ATR(ATR_N) = 참 범위의 ATR_N일 단순 평균."""
    d = df.copy()
    d["sma"] = d["Close"].rolling(sma_n or SMA_N).mean()
    prev = d["Close"].shift(1)
    tr = pd.concat([d["High"] - d["Low"], (d["High"] - prev).abs(), (d["Low"] - prev).abs()], axis=1).max(axis=1)
    d["atr"] = tr.rolling(ATR_N).mean()
    return d


def signal(row, allow_short: bool) -> int | None:
    if pd.isna(row["sma"]) or pd.isna(row["atr"]):
        return None
    if row["Close"] > row["sma"]:
        return 1
    return -1 if allow_short else 0


@dataclass
class Trade:
    ticker: str
    side: int
    entry_date: str
    entry: float
    exit_date: str = ""
    exit: float = 0.0
    reason: str = ""
    ret: float = 0.0  # 증거금 대비 순손익 비율 (비용·펀딩 포함)


@dataclass
class Result:
    equity: pd.Series
    trades: list = field(default_factory=list)
    exposure_days: int = 0
    liquidations: int = 0
    ruin_date: str = ""


def run_sleeve(df: pd.DataFrame, start: str, end: str, leverage: float = 1, allow_short: bool = False,
               ticker: str = "", stops: bool = True, frac: pd.Series | None = None) -> Result:
    """코인 하나, 자산 1.0 에서 시작. df 는 add_indicators 뒤 (start 이전 행 포함).

    stops=False 면 손절·익절(과 그 뒤 잠금)을 쓰지 않는다. frac 을 주면 진입 때 자산의 그 비율(전일 값)만 넣고
    나머지는 현금으로 둔다 (NaN 이면 진입 안 함). 둘 다 기본값이면 첫 등록(H1·H2) 동작 그대로다."""
    L = float(leverage)
    cost = FEE + SLIP
    liq_move = 1.0 / L - MAINT
    idx = df.index
    days = [i for i, t in enumerate(idx) if pd.Timestamp(start) <= t <= pd.Timestamp(end)]
    eq_out = {}
    trades: list[Trade] = []
    cash = 1.0          # 포지션 없을 때 자산
    pos = 0             # +1 롱, −1 숏, 0 없음
    margin = 0.0        # 진입 때 넣은 증거금(=그때 자산)
    entry = stop = tp = 0.0
    paid = 0.0          # 이 포지션에서 이미 낸 비용·펀딩 (증거금 단위 아님, 자산 단위)
    lock = 0            # 손절·익절 뒤 같은 방향 재진입 금지
    exposure = 0
    liqs = 0
    ruin = ""
    cur: Trade | None = None

    def mtm(price):
        return margin * (1 + L * pos * (price / entry - 1)) - paid

    def close_pos(i, price, reason):
        nonlocal cash, pos, margin, paid, cur
        notional = margin * L * price / entry
        paid += notional * cost
        val = max(mtm(price), 0.0)
        cur.exit_date, cur.exit, cur.reason = str(idx[i].date()), price, reason
        cur.ret = val / margin - 1
        trades.append(cur)
        cash, pos, margin, paid, cur = cash + val, 0, 0.0, 0.0, None

    for k, i in enumerate(days):
        bar = df.iloc[i]
        o, h, lo, c = bar["Open"], bar["High"], bar["Low"], bar["Close"]
        if ruin:
            eq_out[idx[i]] = 0.0
            continue
        prev = df.iloc[i - 1] if i > 0 else None
        sig = signal(prev, allow_short) if prev is not None else None
        # 잠금 풀기: 신호가 잠근 방향과 달라지면
        if lock and sig is not None and sig != lock:
            lock = 0
        want = pos if sig is None else sig
        if lock and want == lock:
            want = 0
        # 1) 시가: 신호 바뀜 → 청산 / 진입
        if pos != 0 and want != pos:
            close_pos(i, o, "신호 바뀜")
        f = 1.0 if frac is None else frac.iloc[i - 1]
        if pos == 0 and want != 0 and cash > 0 and f == f and f > 0:
            pos, margin, entry = want, cash * min(float(f), 1.0), o
            paid = margin * L * cost
            atr = prev["atr"]
            stop = entry - pos * STOP_ATR * atr
            tp = entry + pos * TP_ATR * atr
            cur = Trade(ticker, pos, str(idx[i].date()), entry)
            cash = cash - margin
        # 2) 장중: 청산(강제) → 손절 → 익절 (손절 먼저)
        if pos != 0:
            exposure += 1
            liq_px = entry * (1 - pos * liq_move)
            worst = lo if pos == 1 else h
            best = h if pos == 1 else lo
            gap_stop = stops and ((o <= stop) if pos == 1 else (o >= stop))
            stop_hit = stops and ((worst <= stop) if pos == 1 else (worst >= stop))
            liq_hit = (worst <= liq_px) if pos == 1 else (worst >= liq_px)
            liq_before_stop = (not stops) or ((liq_px >= stop) if pos == 1 else (liq_px <= stop))
            gap_liq = (o <= liq_px) if pos == 1 else (o >= liq_px)
            if liq_hit and (liq_before_stop or gap_liq):
                cur.exit_date, cur.exit, cur.reason, cur.ret = str(idx[i].date()), liq_px, "청산", -1.0
                trades.append(cur)
                liqs += 1
                pos, margin, paid, cur = 0, 0.0, 0.0, None
                if cash <= 0:
                    ruin = str(idx[i].date())
                eq_out[idx[i]] = cash
                continue
            if gap_stop:
                d = pos; close_pos(i, o, "손절(갭)"); lock = d
            elif stop_hit:
                d = pos; close_pos(i, stop, "손절"); lock = d
            elif stops and ((best >= tp) if pos == 1 else (best <= tp)):
                d = pos; close_pos(i, max(o, tp) if d == 1 else min(o, tp), "익절"); lock = d
        # 3) 종가: 펀딩 → 평가
        if pos != 0:
            paid += margin * L * (c / entry) * FUNDING_DAY
            val = mtm(c)
            if val <= 0:
                cur.exit_date, cur.exit, cur.reason, cur.ret = str(idx[i].date()), c, "청산", -1.0
                trades.append(cur)
                liqs += 1
                pos, margin, paid, cur = 0, 0.0, 0.0, None
                if cash <= 0:
                    ruin = str(idx[i].date())
                eq_out[idx[i]] = cash
                continue
            eq_out[idx[i]] = cash + val
        else:
            eq_out[idx[i]] = cash
    # 기간 끝: 마지막 종가로 청산 (비용 포함)
    if pos != 0 and days:
        last = days[-1]
        close_pos(last, df.iloc[last]["Close"], "기간 끝")
        eq_out[idx[last]] = cash
    return Result(pd.Series(eq_out, dtype=float), trades, exposure, liqs, ruin)


def buy_hold(df: pd.DataFrame, start: str, end: str) -> pd.Series:
    d = df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]
    if d.empty:
        return pd.Series(dtype=float)
    units = (1 - FEE - SLIP) / d["Open"].iloc[0]
    return d["Close"] * units


def metrics(eq: pd.Series, start_val: float = 1.0) -> dict:
    if eq.empty:
        return dict(total=float("nan"), cagr=float("nan"), mdd=float("nan"), calmar=float("nan"))
    total = eq.iloc[-1] / start_val - 1
    years = max((eq.index[-1] - eq.index[0]).days + 1, 1) / 365.25
    cagr = (eq.iloc[-1] / start_val) ** (1 / years) - 1 if eq.iloc[-1] > 0 else -1.0
    peak = pd.concat([pd.Series([start_val]), eq.reset_index(drop=True)]).cummax().iloc[1:].values
    dd = (eq.values / peak) - 1
    mdd = float(dd.min())
    calmar = cagr / abs(mdd) if mdd < 0 else float("inf")
    return dict(total=float(total), cagr=float(cagr), mdd=mdd, calmar=float(calmar))


def trade_stats(trades: list) -> dict:
    n = len(trades)
    if n == 0:
        return dict(n=0, win=float("nan"), exp=float("nan"), payoff=float("nan"))
    r = [t.ret for t in trades]
    wins = [x for x in r if x > 0]
    losses = [x for x in r if x <= 0]
    payoff = (sum(wins) / len(wins)) / abs(sum(losses) / len(losses)) if wins and losses and sum(losses) != 0 else float("nan")
    return dict(n=n, win=len(wins) / n, exp=sum(r) / n, payoff=payoff)


def verdict(strat: dict, bench: dict, ts: dict) -> list:
    """6절 기준 5개. 계산 못 한 값(NaN)은 미충족."""
    def ok(x):
        return bool(x) if not (isinstance(x, float) and math.isnan(x)) else False
    def safe(f):
        try:
            v = f()
            return False if v is None else ok(v)
        except Exception:
            return False
    return [
        ("비용 뒤 총수익률 > 0", safe(lambda: strat["total"] > 0)),
        ("Calmar ≥ 단순 보유 Calmar", safe(lambda: strat["calmar"] >= bench["calmar"])),
        (f"|MDD| ≤ |단순 보유 MDD| × {MDD_RATIO:g}", safe(lambda: abs(strat["mdd"]) <= abs(bench["mdd"]) * MDD_RATIO)),
        (f"거래 수 ≥ {MIN_TRADES}", safe(lambda: ts["n"] >= MIN_TRADES)),
        ("거래당 기대값 > 0", safe(lambda: ts["exp"] > 0)),
    ]


def _load_qc(path: Path | None = None) -> dict | None:
    """자료 점검 문턱 값 (비공개 파일, 없으면 그 점검은 건너뜀 — 판정에는 쓰지 않는 보고용)."""
    try:
        q = json.loads((path or QC_PARAMS).read_text(encoding="utf-8"))
        return dict(range_window=int(q["range_window"]), range_mult=float(q["range_mult"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def data_check(df: pd.DataFrame, qc: dict | None = None) -> dict:
    """자료 점검 (세기만 한다 — 고치거나 빼지 않고, 판정 기준에도 안 들어간다).

    stale_bars: 시가·고가·저가·종가가 모두 같은 봉 또는 앞 봉과 네 값이 똑같은 봉 (시세가 멈춘 자료 의심).
    range_outliers: 봉 폭(고가−저가)/종가 가 앞선 봉들 폭 중앙값의 몇 배를 넘는 봉 (가짜 꼬리 의심, 사람이 확인).
                    문턱 값(qc)이 없으면 None — 0 으로 치지 않는다.
    """
    full = pd.date_range(df.index.min(), df.index.max(), freq="D")
    ohlc = df[["Open", "High", "Low", "Close"]]
    flat = ohlc.nunique(axis=1) == 1
    same_as_prev = (ohlc == ohlc.shift(1)).all(axis=1)
    outliers = None
    if qc:
        rng = (df["High"] - df["Low"]) / df["Close"]
        base = rng.shift(1).rolling(qc["range_window"]).median()
        outliers = int((rng > base * qc["range_mult"]).sum())
    return dict(
        rows=len(df),
        missing_days=int(len(full.difference(df.index))),
        dup_days=int(df.index.duplicated().sum()),
        zero_price=int(((ohlc <= 0).any(axis=1)).sum()),
        high_lt_low=int((df["High"] < df["Low"]).sum()),
        stale_bars=int((flat | same_as_prev).sum()),
        range_outliers=outliers,
    )


def load_prices(end: str) -> dict:
    import yfinance as yf
    out = {}
    for t in TICKERS:
        d = yf.download(t, start=DATA_START, end=str((pd.Timestamp(end) + pd.Timedelta(days=2)).date()),
                        interval="1d", auto_adjust=False, progress=False)
        if isinstance(d.columns, pd.MultiIndex):
            d.columns = d.columns.get_level_values(0)
        d.index = pd.to_datetime(d.index).tz_localize(None).normalize()
        d = d[~d.index.duplicated(keep="first")]
        out[t] = d[["Open", "High", "Low", "Close"]].dropna()
    return out


def evaluate(prices: dict, start: str, end: str) -> dict:
    ind = {t: add_indicators(d) for t, d in prices.items()}
    bh = {t: buy_hold(ind[t], start, end) for t in ind}
    bh_comb = (0.5 * bh[TICKERS[0]] + 0.5 * bh[TICKERS[1]]).dropna()
    qc = _load_qc()
    rep = dict(period=(start, end), data={t: data_check(prices[t], qc) for t in prices},
               bench={t: metrics(bh[t]) for t in bh}, bench_comb=metrics(bh_comb), runs={})
    for name, short in (("H1", False), ("H2", True)):
        for L in LEVERAGES:
            res = {t: run_sleeve(ind[t], start, end, L, short, t) for t in ind}
            comb = (0.5 * res[TICKERS[0]].equity + 0.5 * res[TICKERS[1]].equity).dropna()
            allt = res[TICKERS[0]].trades + res[TICKERS[1]].trades
            m, ts = metrics(comb), trade_stats(allt)
            ndays = len(comb)
            rep["runs"][f"{name}_{L}x"] = dict(
                comb=m, trades=ts,
                per={t: dict(**metrics(res[t].equity), **trade_stats(res[t].trades),
                             liq=res[t].liquidations, ruin=res[t].ruin_date) for t in res},
                exposure=sum(r.exposure_days for r in res.values()) / (2 * ndays) if ndays else float("nan"),
                verdict=verdict(m, rep["bench_comb"], ts) if L == 1 else None,
            )
    # 두 번째 사전 등록 (H3): 같은 자료·같은 기간·같은 기준으로 같은 실행에서 함께 돌린다
    c2 = _load_c2()
    if c2 is not None:
        if not c2_same_terms(c2):
            sys.exit("두 번째 사전 등록의 비용·기간·판정 기준이 첫 등록과 다름 — 돌리지 않음")
        ind2 = {t: add_indicators(prices[t], c2["sma_n"]) for t in prices}
        res = {t: run_sleeve(ind2[t], start, end, 1, False, t, stops=False, frac=entry_fraction(prices[t], c2)) for t in ind2}
        comb = (0.5 * res[TICKERS[0]].equity + 0.5 * res[TICKERS[1]].equity).dropna()
        m, ts = metrics(comb), trade_stats(res[TICKERS[0]].trades + res[TICKERS[1]].trades)
        ndays = len(comb)
        rep["runs"]["H3_1x"] = dict(
            comb=m, trades=ts,
            per={t: dict(**metrics(res[t].equity), **trade_stats(res[t].trades),
                         liq=res[t].liquidations, ruin=res[t].ruin_date) for t in res},
            exposure=sum(r.exposure_days for r in res.values()) / (2 * ndays) if ndays else float("nan"),
            verdict=verdict(m, rep["bench_comb"], ts),
        )
    return rep


def pct(x):
    return "N/A" if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else f"{x * 100:.1f}%"


def num(x):
    return "N/A" if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else f"{x:.2f}"


def to_md(rep: dict, label: str) -> str:
    s, e = rep["period"]
    L = [f"# 코인 신호 R-C1 — {label} ({s} ~ {e})", "",
         "사전 등록: research/prereg/R-C1-1.md (H1·H2), research/prereg/R-C2-1.md (H3, 값 파일이 있을 때만). 생존·선택 편향 있음 (지금 1·2등 코인만).", "",
         "## 자료 점검", "| 코인 | 행 | 빈 날 | 중복 | 0 가격 | 고가<저가 | 멈춘 봉 | 큰 꼬리(확인 필요) |", "|---|---|---|---|---|---|---|---|"]
    for t, d in rep["data"].items():
        out = "N/A" if d.get("range_outliers") is None else d["range_outliers"]
        L.append(f"| {t} | {d['rows']} | {d['missing_days']} | {d['dup_days']} | {d['zero_price']} | {d['high_lt_low']} | "
                 f"{d.get('stale_bars', 'N/A')} | {out} |")
    L += ["", "멈춘 봉·큰 꼬리는 세기만 한다 (자료를 고치거나 빼지 않음, 판정 기준 아님). 0 이 아니면 다른 자료원과 눈으로 대조."]
    L += ["", "## 단순 보유 (1배)", "| 대상 | 총수익 | CAGR | MDD | Calmar |", "|---|---|---|---|---|"]
    for t, m in list(rep["bench"].items()) + [("50:50", rep["bench_comb"])]:
        L.append(f"| {t} | {pct(m['total'])} | {pct(m['cagr'])} | {pct(m['mdd'])} | {num(m['calmar'])} |")
    L += ["", "## 전략 (50:50 합산)", "| 실행 | 총수익 | CAGR | MDD | Calmar | 거래 | 승률 | 기대값/거래 | 손익비 | 노출 | 청산(BTC/ETH) |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for k, r in rep["runs"].items():
        m, ts = r["comb"], r["trades"]
        liq = "/".join(f"{r['per'][t]['liq']}{'(' + r['per'][t]['ruin'] + ')' if r['per'][t]['ruin'] else ''}" for t in TICKERS)
        L.append(f"| {k} | {pct(m['total'])} | {pct(m['cagr'])} | {pct(m['mdd'])} | {num(m['calmar'])} | {ts['n']} | "
                 f"{pct(ts['win'])} | {pct(ts['exp'])} | {num(ts['payoff'])} | {pct(r['exposure'])} | {liq} |")
    L += ["", "## 판정 (1배만, 기준 5개 모두 충족 = 합격)"]
    for k, r in rep["runs"].items():
        if r["verdict"] is None:
            continue
        passed = all(v for _, v in r["verdict"])
        n = r["trades"]["n"]
        word = "합격" if passed else (f"판단 보류 (거래 {MIN_TRADES} 미만)" if n < MIN_TRADES else "탈락")
        L.append(f"- **{k[:2]}: {word}** — " + ", ".join(f"{name} {'✅' if v else '❌'}" for name, v in r["verdict"]))
    L += ["", "·".join(str(x) for x in LEVERAGES[1:]) + "배는 기록용 (판정 안 함, 실전 제안 안 함).",
          "H3 의 거래당 기대값·승률은 그 거래에 넣은 금액 기준이다 (자산 전체 기준 아님)."]
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", choices=list(PERIODS), required=True)
    ap.add_argument("--holdout-once", action="store_true", help="홀드아웃 공식 1회 실행 확인")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    if a.period == "holdout":
        if not a.holdout_once:
            sys.exit("홀드아웃은 --holdout-once 를 붙여야 돈다 (사전 등록: 딱 1번)")
        done = sorted((ROOT / "reports").glob(HOLDOUT_REPORT_GLOB))
        if done:
            sys.exit(f"홀드아웃은 이미 돌았다: {done[0].relative_to(ROOT)}")
    s, e = PERIODS[a.period]
    prices = load_prices(e)
    bad = [t for t in TICKERS if t not in prices or prices[t].empty]
    if bad:
        sys.exit(f"시세 없음: {', '.join(bad)} — 판정 안 함 (자료 없음은 합격이 아님)")
    rep = evaluate(prices, s, e)
    md = to_md(rep, "연구 기간" if a.period == "research" else "홀드아웃 (공식 1회)")
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
