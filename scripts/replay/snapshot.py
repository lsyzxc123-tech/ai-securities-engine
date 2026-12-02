"""[1] 날짜별 자료 묶음 — 신호일 d 에 알 수 있던 정보만으로 실전과 같은 특징표를 만든다 (AI 호출 없음).

- 가격 지표: yfinance 일봉을 d 까지 잘라 실전 features.py 와 같은 계산. 수익률 등 비율은 배당 보정 가격,
  close 는 d 당일 실제 종가 (d 이후 분할은 되돌림 — 실전 '그날 종가'와 같은 수준)
- 재무·pe·pb: SEC 공시 중 제출일 ≤ d 인 값 (replay/edgar.py). fwd_pe 는 항상 빈칸 (과거 값 없음)
- 뉴스: Alpaca, 작성 시각 ≤ d 23:30 UTC 인 최신 3개 (replay/news.py)
- 누출 점검: 묶음마다 가격 마지막 날 = d, 공시 제출일 ≤ d, 뉴스 시각 ≤ 기준 시각. 어기면 전체 중단
결과: replay/<ID>/snapshots/<d>.csv, <d>-news.json, _leak_check.csv
"""
import json
import sys
import time
from pathlib import Path

import pandas as pd
import yfinance as yf

import features as F
from replay import edgar, news
from replay.common import END, SNAP, START, cutoff_ts

PROBLEMS: list[str] = []


class LeakError(RuntimeError):
    pass


class ConditionError(RuntimeError):
    """docs/과거재현_prepare조건.md 조건 위반 — AI 호출 전에 중단."""


PRICE_COLS = ["close", "ret_5", "ret_20", "ret_60", "rs_20", "rsi14", "dist_ma50", "dist_ma200",
              "off_52w_high", "atr_pct"]                       # 조건 3: 실전과 차이 0
BLANK_COLS = ["pe", "pb"] + F.STMT_COLS                        # 조건 4: 종목별 빈칸 보고 (fwd_pe 는 항상 빈칸)
LIVE_DAYS = ["2026-11-03", "2026-11-04"]
SHARE_GAP_MAX = 100.0                                          # 조건 5 (2026-11-07 보완): %p
LIVE_FEAT = Path("desk/features")


def price_row(t: str, c: pd.Series, h: pd.Series, l: pd.Series, v: pd.Series, spy: pd.Series) -> dict:
    """features.main() 의 가격 지표 계산과 같은 식 (c·h·l·v·spy 는 d 까지 자른 배당 보정 일봉)."""
    pct = F.pct
    return {
        "ticker": t, "close": c.iloc[-1],
        "ret_5": pct(c.iloc[-1], c.iloc[-6]), "ret_20": pct(c.iloc[-1], c.iloc[-21]),
        "ret_60": pct(c.iloc[-1], c.iloc[-61]),
        "rs_20": pct(c.iloc[-1], c.iloc[-21]) - pct(spy.iloc[-1], spy.iloc[-21]),
        "rsi14": F.rsi(c),
        "dist_ma50": pct(c.iloc[-1], c.tail(50).mean()),
        "dist_ma200": pct(c.iloc[-1], c.tail(200).mean()) if len(c) >= 200 else None,
        "off_52w_high": pct(c.iloc[-1], c.tail(252).max()),
        "rvol": v.iloc[-1] / v.iloc[-51:-1].mean() if v.iloc[-51:-1].mean() > 0 else None,
        "atr_pct": F.atr_pct(h, l, c),
    }


def one_year(s: pd.Series, d: pd.Timestamp) -> pd.Series:
    """실전 yf.download(period='1y') 처럼 d 기준 최근 1년만."""
    return s[(s.index > d - pd.DateOffset(years=1)) & (s.index <= d)]


def split_factor_after(splits: pd.Series, d: pd.Timestamp) -> float:
    if splits is None or splits.empty:
        return 1.0
    after = splits[splits.index > d]
    return float(after.prod()) if len(after) else 1.0


def _download(tickers: list[str]) -> pd.DataFrame:
    px = yf.download(tickers, start=(START - pd.DateOffset(years=1, days=20)).strftime("%Y-%m-%d"),
                     end=(END + pd.Timedelta(days=1)).strftime("%Y-%m-%d"),
                     auto_adjust=False, progress=False, group_by="column", threads=False)
    if px is None or px.empty:
        return pd.DataFrame()
    px.index = pd.to_datetime(px.index).tz_localize(None).normalize()
    return px


def _missing(px: pd.DataFrame, tickers: list[str]) -> list[str]:
    if px.empty:
        return list(tickers)
    cl = px["Close"]
    return [t for t in tickers if t not in cl.columns or cl[t].dropna().empty]


def download_prices(tickers: list[str]) -> dict[str, pd.DataFrame]:
    """가격 받기. 빠진 종목은 따로 최대 3번 다시 받고, 그래도 없으면 중단 (prepare 조건 1)."""
    want = tickers + [F.BENCH]
    px = _download(want)
    for i in range(3):
        miss = _missing(px, want)
        if not miss:
            break
        print(f"가격 빠진 종목 {miss} — 다시 받기 {i + 1}/3")
        time.sleep(5 * (i + 1))
        add = _download(miss)
        if add.empty:
            continue
        if len(miss) == 1 and not isinstance(add.columns, pd.MultiIndex):
            add.columns = pd.MultiIndex.from_product([add.columns, miss])
        px = add if px.empty else px.drop(columns=[c for c in px.columns if c[1] in miss and c[1] in set(
            add.columns.get_level_values(1))]).join(add, how="outer")
    miss = _missing(px, want)
    if miss:
        raise ConditionError(f"조건 1 위반: 주가를 받지 못한 종목 {miss}")
    fac = px["Adj Close"] / px["Close"]
    return {"close_raw": px["Close"], "close": px["Adj Close"], "high": px["High"] * fac,
            "low": px["Low"] * fac, "vol": px["Volume"]}


def trading_days(spy_close: pd.Series) -> list[pd.Timestamp]:
    idx = spy_close.dropna().index
    return [d for d in idx if START <= d <= END]


def build(tickers: list[str] | None = None) -> list[str]:
    tickers = tickers or F.load_universe()
    P = download_prices(tickers)
    days = trading_days(P["close"][F.BENCH])
    print(f"거래일 {len(days)}일 ({days[0].date()} ~ {days[-1].date()})")

    splits, sector, facts, nws = {}, {}, {}, {}
    ciks = edgar.cik_map()
    news_from = START - pd.Timedelta(days=45)
    for t in tickers:
        tk = yf.Ticker(t)
        try:
            s = tk.splits
            s.index = pd.to_datetime(s.index).tz_localize(None).normalize()
            splits[t] = s
        except Exception as e:
            PROBLEMS.append(f"{t} 분할")
            print(f"{t}: 분할 기록 실패 ({type(e).__name__})")
        try:
            sector[t] = (tk.info or {}).get("sector")
        except Exception as e:
            PROBLEMS.append(f"{t} 섹터")
            print(f"{t}: 섹터 실패 ({type(e).__name__})")
        try:
            facts[t] = edgar.fetch_facts(ciks[t]) if t in ciks else None
            if t not in ciks:
                PROBLEMS.append(f"{t} CIK 없음")
        except Exception as e:
            facts[t] = None
            PROBLEMS.append(f"{t} 공시")
            print(f"{t}: 공시 실패 ({type(e).__name__}: {e})")
        try:
            nws[t] = news.fetch(t, news_from, cutoff_ts(END))
        except Exception as e:
            nws[t] = None
            PROBLEMS.append(f"{t} 뉴스")
            print(f"{t}: 뉴스 실패 ({type(e).__name__}: {e})")
        print(f"{t}: 공시 {0 if facts[t] is None else len(facts[t])}건, 뉴스 {0 if nws[t] is None else len(nws[t])}건")

    if PROBLEMS:
        # 자료가 빠진 채로 판단하면 실전과 달라지므로, 판단 제출 전에 멈춘다 (운영 오류 → 같은 코드로 다시 준비 가능)
        raise RuntimeError(f"자료 받기 실패 {len(PROBLEMS)}건: " + ", ".join(PROBLEMS[:20]))

    SNAP.mkdir(parents=True, exist_ok=True)
    (SNAP / "_conditions_ok.json").unlink(missing_ok=True)
    leak_rows = []
    spy_all = P["close"][F.BENCH].dropna()
    for d in days:
        spy = one_year(spy_all, d)
        rows, news_d, pmax, fmax, nmax = [], {}, [], [], []
        cut = cutoff_ts(d)
        for t in tickers:
            c = one_year(P["close"][t].dropna(), d) if t in P["close"].columns else pd.Series(dtype=float)
            if len(c) < 60 or c.index.max() != d:
                raise ConditionError(f"조건 1 위반: {d.date()} {t} 주가 없음 (일봉 {len(c)}개, 마지막 "
                                     f"{c.index.max().date() if len(c) else '-'})")
            h, l, v = (one_year(P[k][t], d).reindex(c.index) for k in ("high", "low", "vol"))
            pmax.append(c.index.max())
            row = price_row(t, c, h, l, v, spy)
            raw = float(P["close_raw"][t].get(d, float("nan"))) * split_factor_after(splits.get(t), d)
            if pd.isna(raw):
                raw = float(c.iloc[-1])   # 원래 종가가 없으면 d 당일 보정 종가로 대신 (수준만 1~2% 차이)
            row["close"] = raw
            st = edgar.statements_asof(facts[t], d, splits.get(t)) if facts.get(t) is not None else dict.fromkeys(F.STMT_COLS)
            eps_ttm, bvps = st.pop("_eps_ttm", None), st.pop("_bvps", None)
            mf = st.pop("_max_filed", None)
            if mf:
                fmax.append(pd.Timestamp(mf))
            fund = {"pe": raw / eps_ttm if eps_ttm and eps_ttm > 0 else None, "fwd_pe": None,
                    "pb": raw / bvps if bvps else None, "sector": sector.get(t)}
            rows.append({**row, **fund, **{k: st.get(k) for k in F.STMT_COLS}})
            df_n = nws.get(t)
            if df_n is not None and len(df_n):
                sel = df_n[df_n["created_at"] <= cut]
                if len(sel):
                    nmax.append(sel["created_at"].max())
                titles = news.asof(df_n, cut)
                if titles:
                    news_d[t] = titles
        # 누출 점검
        chk = {"date": str(d.date()), "price_max": str(max(pmax).date()) if pmax else "",
               "filed_max": str(max(fmax).date()) if fmax else "",
               "news_max_utc": max(nmax).strftime("%Y-%m-%dT%H:%M:%SZ") if nmax else "", "n_tickers": len(rows),
               "n_news": len(news_d), "spy_max": str(spy.index.max().date())}
        bad = (pmax and max(pmax) != d) or spy.index.max() != d or (fmax and max(fmax) > d) or (nmax and max(nmax) > cut)
        leak_rows.append({**chk, "ok": not bad})
        if bad:
            pd.DataFrame(leak_rows).to_csv(SNAP / "_leak_check.csv", index=False)
            raise LeakError(f"{d.date()} 미래 정보 섞임: {chk}")
        df = pd.DataFrame(rows).round(2)
        df.to_csv(SNAP / f"{d.date()}.csv", index=False)
        (SNAP / f"{d.date()}-news.json").write_text(json.dumps(news_d, ensure_ascii=False, indent=1), encoding="utf-8")
    pd.DataFrame(leak_rows).to_csv(SNAP / "_leak_check.csv", index=False)
    print(f"자료 묶음 {len(days)}일 저장, 누출 점검 전부 통과 → {SNAP}")
    blanks = blank_report([str(d.date()) for d in days])
    blanks.to_csv(SNAP / "_blanks.csv", index=False)
    edgar_tags(facts, blanks).to_csv(SNAP / "_edgar_tags.csv", index=False)
    match = live_match()
    match.to_csv(SNAP / "_live_match.csv", index=False)
    bad = match[(match["kind"] == "price") & ((match["n_diff"] > 0) | (match["n_missing"] > 0))]
    if len(bad):
        raise ConditionError("조건 3 위반: 가격 항목이 실전과 다름\n" + bad.to_string(index=False))
    big = share_gap()
    big.to_csv(SNAP / "_share_gap.csv", index=False)
    if len(big):
        raise ConditionError(f"조건 5 위반: share_chg_yoy 실전 대비 {SHARE_GAP_MAX:.0f}%p 넘는 차이 {len(big)}건\n"
                             + big.to_string(index=False))
    print(f"조건 1~3·5 통과 (40종목 × {len(days)}일, 누출 점검 {len(days)}/{len(days)}, 가격 항목 실전과 차이 0)")
    (SNAP / "_conditions_ok.json").write_text(json.dumps(
        {"conditions": "docs/과거재현_prepare조건.md 1~3", "days": len(days), "tickers": len(tickers), "ok": True}),
        encoding="utf-8")
    return [str(d.date()) for d in days]


def blank_report(days: list[str]) -> pd.DataFrame:
    """조건 4: 종목별·항목별 빈칸 날 수 (89일 중)."""
    frames = [pd.read_csv(SNAP / f"{d}.csv", usecols=["ticker"] + BLANK_COLS) for d in days]
    df = pd.concat(frames)
    out = df.groupby("ticker")[BLANK_COLS].agg(lambda x: int(x.isna().sum())).reset_index()
    out.insert(1, "days", len(days))
    return out


def edgar_tags(facts: dict, blanks: pd.DataFrame) -> pd.DataFrame:
    """빈칸 원인 확인용: 빈칸이 있는 종목이 공시에서 쓰는 태그와 건수."""
    rows = []
    worst = blanks.set_index("ticker")[BLANK_COLS].sum(axis=1)
    for t in worst[worst > 0].index:
        f = facts.get(t)
        if f is None or f.empty:
            rows.append({"ticker": t, "tag": "(공시 없음)", "n": 0, "last_end": "", "forms": ""})
            continue
        for tag, g in f.groupby("tag"):
            rows.append({"ticker": t, "tag": tag, "n": len(g), "last_end": str(g["end"].max().date()),
                         "forms": ",".join(sorted(set(g["form"])))})
    return pd.DataFrame(rows, columns=["ticker", "tag", "n", "last_end", "forms"])


def share_gap() -> pd.DataFrame:
    """조건 5: 11-03·11-04 share_chg_yoy 가 실전과 100%p 넘게 다른 종목 (둘 다 값이 있을 때)."""
    rows = []
    for d in LIVE_DAYS:
        lp, rp = LIVE_FEAT / f"{d}.csv", SNAP / f"{d}.csv"
        if not lp.exists() or not rp.exists():
            continue
        a = pd.read_csv(lp).set_index("ticker")["share_chg_yoy"]
        b = pd.read_csv(rp).set_index("ticker")["share_chg_yoy"]
        both = a.index.intersection(b.index)
        for t in both:
            if pd.notna(a[t]) and pd.notna(b[t]) and abs(a[t] - b[t]) > SHARE_GAP_MAX:
                rows.append({"date": d, "ticker": t, "live": a[t], "replay": b[t], "diff": round(abs(a[t] - b[t]), 2)})
    return pd.DataFrame(rows, columns=["date", "ticker", "live", "replay", "diff"])


def live_match() -> pd.DataFrame:
    """조건 3: 11-03·11-04 재현 vs 실전 특징표. 가격 항목은 차이 0 이어야, 그 밖은 기록만."""
    rows = []
    for d in LIVE_DAYS:
        lp, rp = LIVE_FEAT / f"{d}.csv", SNAP / f"{d}.csv"
        if not lp.exists() or not rp.exists():
            rows.append({"date": d, "column": "(파일)", "kind": "price", "n_common": 0, "n_diff": 0,
                         "n_missing": 1, "max_abs_diff": None, "mean_abs_diff": None, "diff_tickers": "실전 또는 재현 파일 없음"})
            continue
        a, b = pd.read_csv(lp).set_index("ticker"), pd.read_csv(rp).set_index("ticker")
        allt = sorted(set(a.index) | set(b.index))
        com = a.index.intersection(b.index)
        for c in a.columns:
            if c not in b.columns or not pd.api.types.is_numeric_dtype(a[c]):
                continue
            kind = "price" if c in PRICE_COLS else ("volume" if c == "rvol" else "other")
            x, y = a.loc[com, c].round(2), pd.to_numeric(b.loc[com, c], errors="coerce").round(2)
            both = x.notna() & y.notna()
            diff = (x[both] - y[both]).abs()
            dt = sorted(diff[diff > 0.0049].index) + sorted(x.index[x.isna() != y.isna()])
            rows.append({"date": d, "column": c, "kind": kind, "n_common": len(com),
                         "n_diff": len(dt), "n_missing": len(allt) - len(com),
                         "max_abs_diff": round(float(diff.max()), 4) if len(diff) else None,
                         "mean_abs_diff": round(float(diff.mean()), 4) if len(diff) else None,
                         "diff_tickers": " ".join(dt[:15])})
    return pd.DataFrame(rows)

