"""특징표 만들기 — 애널리스트들이 공통으로 보는 분석 재료.

가격·지표는 yfinance 일봉으로 직접 계산하고, 밸류에이션(PE·PB), 분기 재무제표 지표, 뉴스 제목은
받을 수 있을 때만 붙인다.
받지 못한 값은 빈칸(N/A)으로 두고 절대 채워 넣지 않는다.
결과: desk/features/<기준일>.csv, desk/features/<기준일>-news.json
"""
import json
import os
import sys
import time
from pathlib import Path

import pandas as pd
import yfinance as yf

UNIVERSE = Path("firm/universe.txt")
OUT_DIR = Path("desk/features")
BENCH = "SPY"
PROBLEMS: list[str] = []   # 단계 안에서 넘어간 실패 (끝에서 실패 코드로 알림)


def load_universe() -> list[str]:
    lines = UNIVERSE.read_text(encoding="utf-8").splitlines()
    return sorted({l.strip().upper().replace(".", "-") for l in lines if l.strip() and not l.startswith("#")})


def rsi(c: pd.Series, n: int = 14) -> float:
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return float(100 - 100 / (1 + up.iloc[-1] / dn.iloc[-1])) if dn.iloc[-1] > 0 else 100.0


def atr_pct(h: pd.Series, l: pd.Series, c: pd.Series, n: int = 14) -> float:
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return float(tr.ewm(alpha=1 / n, adjust=False).mean().iloc[-1] / c.iloc[-1] * 100)


def pct(a: float, b: float) -> float:
    return (a / b - 1) * 100


# ---------- 분기 재무제표 ----------
STMT_COLS = ["rev_yoy", "eps_yoy", "gross_margin", "gm_chg_yoy", "op_margin", "om_chg_yoy",
             "fcf_margin", "cash_conv", "net_debt_ebitda", "share_chg_yoy", "last_report"]


def item(df: pd.DataFrame, names: list[str]) -> pd.Series | None:
    """재무제표에서 항목 한 줄 (최신 분기가 앞). 항목 이름이 회사마다 달라 후보를 차례로 찾는다."""
    if df is None or getattr(df, "empty", True):
        return None
    for n in names:
        if n in df.index:
            r = df.loc[n]
            if isinstance(r, pd.DataFrame):
                r = r.iloc[0]
            return pd.to_numeric(r, errors="coerce").sort_index(ascending=False)
    return None


def at(s: pd.Series | None, i: int) -> float | None:
    if s is None or len(s) <= i or pd.isna(s.iloc[i]):
        return None
    return float(s.iloc[i])


def ttm(s: pd.Series | None) -> float | None:
    if s is None or len(s) < 4 or s.iloc[:4].isna().any():
        return None
    return float(s.iloc[:4].sum())


def div(a: float | None, b: float | None, scale: float = 100.0) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b * scale


def growth(s: pd.Series | None) -> float | None:
    """최신 분기 vs 4분기 전 (YoY, %). 기준값이 0 이하면 성장률이 의미 없으므로 N/A."""
    a, b = at(s, 0), at(s, 4)
    if a is None or b is None or b <= 0:
        return None
    return (a / b - 1) * 100


def statements(tk) -> dict:
    out = dict.fromkeys(STMT_COLS)
    inc, bal, cf = tk.quarterly_income_stmt, tk.quarterly_balance_sheet, tk.quarterly_cashflow
    rev = item(inc, ["Total Revenue", "Operating Revenue"])
    gp = item(inc, ["Gross Profit"])
    op = item(inc, ["Operating Income", "Total Operating Income As Reported"])
    ni = item(inc, ["Net Income", "Net Income Common Stockholders"])
    eps = item(inc, ["Diluted EPS", "Basic EPS"])
    ebitda = item(inc, ["EBITDA", "Normalized EBITDA"])
    debt = item(bal, ["Total Debt"])
    cash = item(bal, ["Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents"])
    shares = item(bal, ["Ordinary Shares Number", "Share Issued"])
    fcf = item(cf, ["Free Cash Flow"])
    ocf = item(cf, ["Operating Cash Flow"])

    out["rev_yoy"], out["eps_yoy"] = growth(rev), growth(eps)
    gm0, gm4 = div(at(gp, 0), at(rev, 0)), div(at(gp, 4), at(rev, 4))
    om0, om4 = div(at(op, 0), at(rev, 0)), div(at(op, 4), at(rev, 4))
    out["gross_margin"], out["op_margin"] = gm0, om0
    out["gm_chg_yoy"] = gm0 - gm4 if gm0 is not None and gm4 is not None else None   # %p
    out["om_chg_yoy"] = om0 - om4 if om0 is not None and om4 is not None else None   # %p
    out["fcf_margin"] = div(ttm(fcf), ttm(rev))                                       # 최근 4분기 합
    ni_ttm = ttm(ni)
    out["cash_conv"] = div(ttm(ocf), ni_ttm, 1.0) if ni_ttm and ni_ttm > 0 else None  # 영업현금흐름/순이익
    e_ttm = ttm(ebitda)
    if e_ttm and e_ttm > 0 and at(debt, 0) is not None:
        out["net_debt_ebitda"] = (at(debt, 0) - (at(cash, 0) or 0.0)) / e_ttm
    sh0, sh4 = at(shares, 0), at(shares, 4)
    out["share_chg_yoy"] = (sh0 / sh4 - 1) * 100 if sh0 and sh4 else None            # 희석(+)
    if rev is not None and len(rev) and pd.notna(rev.iloc[0]):
        out["last_report"] = pd.Timestamp(rev.index[0]).strftime("%Y-%m-%d")
    return out


def extras(t: str) -> tuple[dict, list[str]]:
    """밸류에이션·재무제표·뉴스 제목. 항목마다 따로 시도해서, 하나가 실패해도 나머지는 살린다."""
    fund = {"pe": None, "fwd_pe": None, "pb": None, "sector": None, **dict.fromkeys(STMT_COLS)}
    news: list[str] = []
    tk = yf.Ticker(t)
    try:
        info = tk.info or {}
        fund.update(pe=info.get("trailingPE"), fwd_pe=info.get("forwardPE"),
                    pb=info.get("priceToBook"), sector=info.get("sector"))
    except Exception as e:
        print(f"{t}: 밸류에이션 생략 ({type(e).__name__})")
        PROBLEMS.append(f"{t} 밸류에이션")
    try:
        fund.update(statements(tk))
    except Exception as e:
        print(f"{t}: 재무제표 생략 ({type(e).__name__})")
        PROBLEMS.append(f"{t} 재무제표")
    try:
        for it in (tk.news or [])[:3]:
            title = it.get("title") or (it.get("content") or {}).get("title")
            if title:
                news.append(str(title)[:120])
    except Exception as e:
        print(f"{t}: 뉴스 생략 ({type(e).__name__})")
        PROBLEMS.append(f"{t} 뉴스")
    time.sleep(0.3)
    return fund, news


def settle_asof(close, high, low, vol, now_et=None):
    """기준일 = 기준 지수(SPY) 종가가 실제로 있는 마지막 날. 반환: (close, high, low, vol, 기준일, 값 없이 온 날짜 또는 None).

    왜 (2026-11-28): 미국 동부 20시쯤 실행(11-25 20:02·11-27 20:15 ET)에서 야후가 '오늘' 줄을 값 없이(빈 칸) 먼저 줬다.
    예전 코드는 표의 마지막 날짜를 그대로 기준일로 써서, 전 거래일 값이 오늘 날짜 파일로 저장됐다
    (desk/features/2026-11-25.csv = 11-24 값, 2026-11-27.csv = 11-25 값). 이제는 값이 있는 마지막 날을 기준일로 한다.
    """
    import freshness as FR   # 23시간 거래 대비 (2026-11-30): 기대 거래일 뒤 날짜의 미완성 봉은 기준일로 안 씀
    cut_at = FR.future_cutoff(now_et)
    close, high, low, vol = (x.loc[:cut_at] for x in (close, high, low, vol))
    spy = close[BENCH].dropna()
    if spy.empty:
        raise RuntimeError(f"{BENCH} 종가를 받지 못함")
    last, raw = spy.index[-1], close.index[-1]
    lag = raw.strftime("%Y-%m-%d") if raw > last else None
    cut = [x.loc[:last] for x in (close, high, low, vol)]
    return (*cut, last.strftime("%Y-%m-%d"), lag)


def already_fixed(asof: str) -> bool:
    """그 기준일 특징표가 이미 있으면 다시 쓰지 않는다 (2026-11-23 사용자 결정).

    왜: 휴장일(예: 11-26 추수감사절)이나 수동 재실행 때 마지막 봉 날짜가 같아서, 이미 커밋된 지난 기준일 파일을
    그 뒤 뉴스·재무값으로 덮어썼다 (11-23 수동 실행이 11-20 파일을 덮어씀 — docs/게이트_판정전_점검_2026-11-23.md 3절).
    일일 업무는 매번 새로 받은 저장소에서 돌므로 '파일이 있다' = 앞선 실행이 확정해 커밋한 파일이다.
    꼭 다시 만들어야 하면 환경 변수 FEATURES_OVERWRITE=1 (사람이 수동으로만).
    """
    return (OUT_DIR / f"{asof}.csv").exists() and os.environ.get("FEATURES_OVERWRITE") != "1"


def main() -> None:
    tickers = load_universe()
    px = yf.download(tickers + [BENCH], period="1y", auto_adjust=True, progress=False, group_by="column")
    if px is None or px.empty:
        raise RuntimeError("가격 데이터를 받지 못함")
    close, high, low, vol = px["Close"], px["High"], px["Low"], px["Volume"]
    close, high, low, vol, asof, lag = settle_asof(close, high, low, vol)
    if lag:
        msg = f"시세 지연: 야후가 {lag} 줄을 값 없이 줌 — 기준일을 {asof} 로 (그 날짜 이름으로 전날 값을 쓰지 않음). 신호일 {lag} 분석은 이 실행에서 빠진다"
        print(f"::warning::{msg}")
        summ = os.environ.get("GITHUB_STEP_SUMMARY")   # 실행 요약에도 남긴다 (조용히 지나가지 않게)
        if summ:
            with open(summ, "a", encoding="utf-8") as f:
                f.write(f"⚠️ {msg}\n")
    if already_fixed(asof):
        print(f"특징표 {asof} 이미 확정 — 다시 쓰지 않음 (휴장일 또는 재실행). 뉴스·재무값도 다시 받지 않음")
        return
    spy = close[BENCH].dropna()

    rows, news_all = [], {}
    for t in tickers:
        if t not in close.columns:
            continue
        c = close[t].dropna()
        if len(c) < 60:
            continue
        h, l, v = high[t].reindex(c.index), low[t].reindex(c.index), vol[t].reindex(c.index)
        row = {
            "ticker": t, "close": c.iloc[-1],
            "ret_5": pct(c.iloc[-1], c.iloc[-6]), "ret_20": pct(c.iloc[-1], c.iloc[-21]),
            "ret_60": pct(c.iloc[-1], c.iloc[-61]),
            "rs_20": pct(c.iloc[-1], c.iloc[-21]) - pct(spy.iloc[-1], spy.iloc[-21]),
            "rsi14": rsi(c),
            "dist_ma50": pct(c.iloc[-1], c.tail(50).mean()),
            "dist_ma200": pct(c.iloc[-1], c.tail(200).mean()) if len(c) >= 200 else None,
            "off_52w_high": pct(c.iloc[-1], c.tail(252).max()),
            "rvol": v.iloc[-1] / v.iloc[-51:-1].mean() if v.iloc[-51:-1].mean() > 0 else None,
            "atr_pct": atr_pct(h, l, c),
        }
        fund, news = extras(t)
        rows.append({**row, **fund})
        if news:
            news_all[t] = news

    df = pd.DataFrame(rows).round(2)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT_DIR / f"{asof}.csv", index=False)
    (OUT_DIR / f"{asof}-news.json").write_text(json.dumps(news_all, ensure_ascii=False, indent=1), encoding="utf-8")
    n_stmt = int(df["rev_yoy"].notna().sum()) if "rev_yoy" in df else 0
    print(f"특징표 {asof}: {len(df)}종목, 재무제표 있는 종목 {n_stmt}개, 뉴스 있는 종목 {len(news_all)}개")
    if PROBLEMS:
        # 특징표는 이미 저장됨(받지 못한 값은 빈칸). 실패 코드로 끝내서 실행 기록에 '실패'로 남긴다.
        print(f"받기 실패 {len(PROBLEMS)}건: " + ", ".join(PROBLEMS[:20]) + (" …" if len(PROBLEMS) > 20 else ""))
        sys.exit(1)


if __name__ == "__main__":
    main()
