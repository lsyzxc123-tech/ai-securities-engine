"""기능 3: 동시 손절·상관 분석 (읽기 전용, 순수 계산).

- 수익률은 배당 조정 안 한 실제 종가의 하루 등락률. 60거래일치가 다 없으면 그 값은 N/A (보간 없음).
- 동시 손절: 손절일 '직전' 60거래일 (손절 전날까지). 보유 종목 상관: 기준 날짜까지의 60거래일.
"""
import pandas as pd

BENCH = "SPY"
WINDOW = 60
THRESHOLD = 0.7
SECTOR_ETF = {"Technology": "XLK", "Healthcare": "XLV", "Financial Services": "XLF", "Consumer Cyclical": "XLY",
              "Consumer Defensive": "XLP", "Energy": "XLE", "Industrials": "XLI", "Basic Materials": "XLB",
              "Real Estate": "XLRE", "Utilities": "XLU", "Communication Services": "XLC"}


def returns(px: dict, tickers: list[str], end: pd.Timestamp, n: int = WINDOW) -> pd.DataFrame:
    """end 까지(포함)의 마지막 n 개 하루 등락률. n 개가 안 되거나 빈 날이 있는 종목은 뺀다."""
    if BENCH not in px:
        return pd.DataFrame()
    days = px[BENCH].index[px[BENCH].index <= end][-n:]
    cols = {}
    for t in dict.fromkeys(tickers):
        df = px.get(t)
        if df is None:
            continue
        r = df["Close"].pct_change().reindex(days)
        if len(days) == n and r.notna().all():
            cols[t] = r
    return pd.DataFrame(cols)


def day_ret(px: dict, t: str | None, day: pd.Timestamp):
    df = px.get(t) if t else None
    if df is None or day not in df.index:
        return None
    i = df.index.get_loc(day)
    return round((float(df["Close"].iloc[i]) / float(df["Close"].iloc[i - 1]) - 1) * 100, 2) if i > 0 else None


def beta(r: pd.DataFrame, t: str):
    if t not in r or BENCH not in r or r[BENCH].var() == 0:
        return None
    return round(float(r[t].cov(r[BENCH]) / r[BENCH].var()), 2)


def pairs(r: pd.DataFrame, tickers: list[str]) -> list[dict]:
    c = r.corr()
    out = []
    for i, a in enumerate(tickers):
        for b in tickers[i + 1:]:
            out.append({"a": a, "b": b, "corr": round(float(c.loc[a, b]), 2) if a in c and b in c else None})
    return out


def multi_stop(day: pd.Timestamp, stopped: list[dict], px: dict, limit: int) -> dict:
    """같은 날 2건 이상 손절된 날의 기록. stopped = 그날 손절된 거래들."""
    prev = px[BENCH].index[px[BENCH].index < day]
    tick = [t["ticker"] for t in stopped]
    r = returns(px, tick + [BENCH], prev[-1]) if len(prev) else pd.DataFrame()
    ps = pairs(r, tick)
    by_sec = {}
    for t in stopped:
        by_sec[t["sector"] or "확인 불가"] = by_sec.get(t["sector"] or "확인 불가", 0) + 1
    top = max(by_sec.values())
    return {"date": day.strftime("%Y-%m-%d"), "n": len(stopped), "spy_ret_pct": day_ret(px, BENCH, day),
            "window": f"{r.index[0]:%Y-%m-%d}~{r.index[-1]:%Y-%m-%d}" if len(r) else None,
            "tickers": [{"ticker": t["ticker"], "sector": t["sector"], "etf": SECTOR_ETF.get(t["sector"]),
                         "etf_ret_pct": day_ret(px, SECTOR_ETF.get(t["sector"]), day), "ret_pct": day_ret(px, t["ticker"], day),
                         "beta": beta(r, t["ticker"]), "pnl": t["pnl"]} for t in stopped],
            "pairs": ps, "sector_counts": by_sec,
            # 섹터 한도는 '같은 섹터 동시 보유 수'만 본다. 손절된 종목이 한도 안에서 통과한 것이므로 한도를 넘는 섹터는 있을 수 없다.
            "sector_limit_verdict": (f"못 막음 — 섹터가 서로 다르거나 한도({limit}) 안 (가장 많은 섹터 {top}개)" if top <= limit
                                     else f"한도({limit}) 초과 섹터 있음 ({top}개) — 확인 필요")}


def holdings(day: pd.Timestamp, held: list[dict], px: dict, limit: int) -> dict:
    """현재 보유 종목의 60일 상관: 0.7 이상인 쌍과, 그 쌍들로 이어지는 묶음(군집)."""
    tick = [t["ticker"] for t in held]
    sec = {t["ticker"]: t["sector"] for t in held}
    r = returns(px, tick, day)
    na = [t for t in tick if t not in r]
    ok = [t for t in tick if t in r]
    ps = pairs(r, ok)
    high = [p for p in ps if p["corr"] is not None and p["corr"] >= THRESHOLD]
    for p in high:
        p["cross_sector"] = sec[p["a"]] != sec[p["b"]]
    parent = {t: t for t in ok}   # 0.7 이상인 쌍으로 이어진 종목끼리 한 묶음

    def find(x):
        while parent[x] != x:
            x = parent[x]
        return x
    for p in high:
        parent[find(p["a"])] = find(p["b"])
    groups = {}
    for t in ok:
        groups.setdefault(find(t), []).append(t)
    clusters = []
    for g in groups.values():
        if len(g) < 2:
            continue
        secs = sorted({sec[t] or "확인 불가" for t in g})
        clusters.append({"tickers": g, "sectors": secs, "cross_sector": len(secs) > 1,
                         "sector_limit_verdict": (f"섹터가 달라 섹터 한도({limit})로는 못 막음" if len(secs) > 1
                                                  else f"같은 섹터 — 섹터 한도({limit})가 {limit}개까지로 제한")})
    return {"date": day.strftime("%Y-%m-%d"), "n_held": len(tick), "na": na,
            "window": f"{r.index[0]:%Y-%m-%d}~{r.index[-1]:%Y-%m-%d}" if len(r) else None,
            "matrix": {a: {b: round(float(v), 2) for b, v in row.items()} for a, row in r.corr().to_dict().items()} if len(r) else {},
            "high_pairs": high, "clusters": clusters}
