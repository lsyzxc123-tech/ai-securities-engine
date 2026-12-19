"""과거 리허설 — 이미 쌓인 실전 추천 기록을 날짜 순서대로 다시 재생해서 게이트를 시험한다.

하루씩 진행하면서 "그날까지의 데이터만" 보고 판정·진입·청산하므로 미래 정보를 쓰지 않는다.
세 가지를 비교한다.
  A. 게이트 적용 : 지금 규칙(firm/gate_rules.yaml) 그대로 — 거절·한도·킬스위치 포함
  B. 게이트 없이 : 같은 티켓을 전부 매수 (수량·손절·익절·보유기간은 A와 동일)
  C. SPY 보유    : 같은 기간
결과: reports/리허설.md, ledger/rehearsal/*.csv, ledger/rehearsal_summary.json (대시보드용)

주의: 추천 기록이 짧으면(몇 주) 결과는 참고용이다. 표본 수를 같이 본다.
"""
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yaml

import engine_params as EP   # 비공개 기준 숫자 (못 읽으면 실행을 멈춤)
import gate as G

OUT_DIR = Path("ledger/rehearsal")
REPORT = Path("reports/리허설.md")
SUMMARY = Path("ledger/rehearsal_summary.json")


def load_candidates() -> pd.DataFrame:
    files = [f for f in G.CAND.glob("*.csv") if f.stat().st_size > 0]
    if not files:
        return pd.DataFrame()
    c = pd.concat((pd.read_csv(f) for f in files), ignore_index=True)
    c["date"] = pd.to_datetime(c["date"]).dt.strftime("%Y-%m-%d")
    c["ticker"] = c["ticker"].astype(str).str.upper().str.replace(".", "-", regex=False)
    return c.drop_duplicates(["date", "dept", "ticker"], keep="last")


def tickets_for(c: pd.DataFrame, day: str, params: dict) -> pd.DataFrame:
    d = c[c["date"] == day].copy()
    if d.empty:
        return d
    d["norm"] = d.groupby("dept")["score"].rank(pct=True)
    d["w"] = d["dept"].map(lambda x: params.get(f"weight_{x}", 0.0))
    d["contrib"] = d["norm"] * d["w"]
    g = d.groupby("ticker").agg(composite=("contrib", "sum"), depts=("dept", lambda x: ", ".join(sorted(set(x))))).reset_index()
    g = g[g["composite"] >= params["min_composite"]].sort_values("composite", ascending=False)
    return g.head(int(params["top_n"]))


def hist_meta(t: str) -> dict:
    """섹터와 과거·미래 실적 발표일 목록 (리허설은 '그날 기준 다음 실적일'이 필요)."""
    import yfinance as yf
    out = {"sector": None, "earnings": []}
    tk = yf.Ticker(t)
    try:
        out["sector"] = (tk.info or {}).get("sector")
    except Exception:
        pass
    try:
        ed = tk.get_earnings_dates(limit=24)
        if ed is not None and len(ed):
            out["earnings"] = sorted({pd.Timestamp(x).tz_localize(None).date() if pd.Timestamp(x).tzinfo else pd.Timestamp(x).date()
                                      for x in ed.index})
    except Exception:
        pass
    time.sleep(0.2)
    return out


def next_earn(m: dict, day: str):
    d0 = pd.Timestamp(day).date()
    fut = [d for d in m["earnings"] if d > d0]
    return fut[0] if fut else None


def cut(px: dict, day: pd.Timestamp, keys) -> dict:
    return {k: px[k][px[k].index <= day] for k in keys if k in px}


def metrics(eq: pd.DataFrame, book: pd.DataFrame, account: float) -> dict:
    cl = book[(book["status"] == "closed") & book["pnl_usd"].notna()]
    pnl = pd.to_numeric(cl["pnl_usd"], errors="coerce")
    r = pd.to_numeric(cl["r_multiple"], errors="coerce")
    e = eq["equity"].astype(float) if not eq.empty else pd.Series([account])
    dd = ((e / e.cummax()) - 1).min() * 100
    gains, losses = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    realized = float(pnl.sum()) if len(cl) else 0.0
    total = float(e.iloc[-1]) - account
    wins, loss = pnl[pnl > 0], pnl[pnl < 0]
    ret = float(e.iloc[-1] / account - 1)
    cagr = ((1 + ret) ** (252 / len(e)) - 1) * 100 if len(e) and ret > -1 else None
    return {"return_pct": round((e.iloc[-1] / account - 1) * 100, 2), "mdd_pct": round(float(dd), 2),
            # 공통 지표 (docs/공통지표.md): CAGR·칼마는 기간이 짧으면 참고용
            "days": int(len(e)), "cagr_pct": round(cagr, 1) if cagr is not None else None,
            "calmar": round(cagr / abs(float(dd)), 2) if cagr is not None and dd < 0 else None,
            "payoff": round(float(wins.mean() / -loss.mean()), 2) if len(wins) and len(loss) else None,
            "realized_pct": round(realized / account * 100, 2), "unrealized_pct": round((total - realized) / account * 100, 2),
            "trades": int(len(cl)), "open": int((book["status"] == "open").sum()),
            "win_pct": round(float((pnl > 0).mean() * 100), 1) if len(cl) else None,
            "avg_r": round(float(r.mean()), 2) if len(cl) else None,
            "profit_factor": round(float(gains / losses), 2) if losses > 0 else None}


def run(c: pd.DataFrame, px: dict, metas: dict, rules: dict, params: dict, use_gate: bool):
    holding = int(params["holding_days"])
    days = sorted(c["date"].unique())
    idx = px[G.BENCH].index
    cal = idx[idx >= pd.Timestamp(days[0])]
    book = G.load_book().iloc[0:0].copy()
    vetoes = G.load_vetoes()
    decisions = []
    for day in cal:
        ds = day.strftime("%Y-%m-%d")
        keys = set(book["ticker"].dropna()) | {G.BENCH}
        tk = tickets_for(c, ds, params) if ds in days else pd.DataFrame()
        keys |= set(tk["ticker"]) if not tk.empty else set()
        pxd = cut(px, day, keys)
        book = G.update_book(book, pxd, rules, holding)
        if tk.empty:
            continue
        ks = G.kill_switch(G.equity_curve(book, pxd, rules["account_usd"]), rules) if use_gate else \
            {"halted": False, "reasons": [], "equity": rules["account_usd"]}
        reg = G.regime(pxd.get(G.BENCH), rules.get("regime")) if use_gate else None
        approved, rows = [], []
        for _, t in tk.iterrows():
            m = metas.get(t["ticker"], {"sector": None, "earnings": []})
            mm = {"sector": m["sector"], "earnings": next_earn(m, ds),
                  "veto": G.veto_for(vetoes, t["ticker"], ds, rules["compliance"].get("earnings_veto"))}
            if use_gate:
                fails, warns, plan = G.judge(t["ticker"], ds, pxd.get(t["ticker"]), mm, book, rules, holding, ks, approved, reg)
            else:
                fails, warns, plan = ([] if t["ticker"] in pxd else ["가격 데이터 없음"]), [], {}
            ok = not fails
            decisions.append({"signal_date": ds, "ticker": t["ticker"], "depts": t["depts"],
                              "decision": "통과" if ok else "거절", "fails": " | ".join(fails), "warns": " | ".join(warns)})
            if ok:
                approved.append({"ticker": t["ticker"], "sector": mm["sector"], "risk_usd": plan.get("risk_usd", 0)})
                rows.append({c_: None for c_ in G.BOOK_COLS} | {
                    "id": f"{ds}-{t['ticker']}", "ticker": t["ticker"], "sector": mm["sector"], "signal_date": ds,
                    "status": "pending", "risk_usd": plan.get("risk_usd"), "depts": t["depts"],
                    "risk_scale": plan.get("risk_scale", 1.0)})
        if rows:
            book = pd.concat([book, pd.DataFrame(rows, columns=G.BOOK_COLS)], ignore_index=True).astype(object)
    last = cal[-1]
    book = G.update_book(book, cut(px, last, set(book["ticker"].dropna()) | {G.BENCH}), rules, holding)
    eq = G.equity_curve(book, px, rules["account_usd"])
    return book, eq, pd.DataFrame(decisions)


def spy_metrics(px: dict, start: str) -> dict:
    s = px[G.BENCH]["Close"]
    s = s[s.index >= pd.Timestamp(start)]
    ret, dd = float(s.iloc[-1] / s.iloc[0] - 1), float(((s / s.cummax()) - 1).min() * 100)
    cagr = ((1 + ret) ** (252 / max(len(s) - 1, 1)) - 1) * 100
    return {"return_pct": round(ret * 100, 2), "mdd_pct": round(dd, 2), "cagr_pct": round(cagr, 1),
            "calmar": round(cagr / abs(dd), 2) if dd < 0 else None}


def by_dept(book: pd.DataFrame) -> list[dict]:
    cl = book[(book["status"] == "closed") & book["pnl_usd"].notna()].copy()
    if cl.empty:
        return []
    cl["dept"] = cl["depts"].astype(str).str.split(", ")
    cl = cl.explode("dept")
    out = []
    for d, g in cl.groupby("dept"):
        pnl, r = pd.to_numeric(g["pnl_usd"]), pd.to_numeric(g["r_multiple"])
        out.append({"dept": d, "trades": int(len(g)), "win_pct": round(float((pnl > 0).mean() * 100), 1),
                    "avg_r": round(float(r.mean()), 2), "pnl": round(float(pnl.sum()), 0)})
    return sorted(out, key=lambda x: -x["trades"])


# ---------- 시장 국면별 성과 (정의: docs/국면별_성과_기준.md — chart-ai 와 같음) ----------
MARKET = {"up": "상승", "side": "횡보", "down": "하락"}
# 국면 분류 숫자는 비공개 firm/engine_params.yaml `regime` (공개 엔진에는 값을 두지 않는다)
MARKET_MA, MARKET_LOOKBACK, MARKET_BAND = (EP.param("regime", k) for k in ("ma_days", "lookback_days", "band"))


def market_regime(spy_close: pd.Series) -> pd.Series:
    """날짜별 국면 코드(그날 종가 기준). 자료가 모자란 날은 'na'."""
    ma, mom = spy_close.rolling(MARKET_MA).mean(), spy_close / spy_close.shift(MARKET_LOOKBACK) - 1
    out = pd.Series("side", index=spy_close.index)
    out[(spy_close > ma) & (mom >= MARKET_BAND)] = "up"
    out[(spy_close < ma) & (mom <= -MARKET_BAND)] = "down"
    out[ma.isna() | mom.isna()] = "na"
    return out


def by_market(book: pd.DataFrame, eq: pd.DataFrame, spy_close: pd.Series, account: float) -> list[dict]:
    """국면별: 그 날들만 이은 계좌·SPY 수익률(전 거래일 종가 기준 국면), 청산 거래 성적(신호일 종가 기준 국면)."""
    mk = market_regime(spy_close)
    prev = mk.shift(1).fillna("na")
    e = pd.Series(eq["equity"].astype(float).values, index=pd.to_datetime(eq["date"])) if not eq.empty else pd.Series(dtype=float)
    dr = (e / e.shift(1).fillna(account) - 1) if len(e) else e
    sr = spy_close.pct_change().reindex(dr.index)
    cl = book[(book["status"] == "closed") & book["pnl_usd"].notna()].copy()
    cl["mk"] = [mk.get(pd.Timestamp(d), "na") for d in cl["signal_date"]] if len(cl) else []
    out = []
    for code, name in MARKET.items():
        days = dr.index[[prev.get(d, "na") == code for d in dr.index]]
        g = cl[cl["mk"] == code]
        pnl, r = pd.to_numeric(g["pnl_usd"]), pd.to_numeric(g["r_multiple"])
        gains, losses = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
        out.append({"market": name, "days": int(len(days)),
                    "return_pct": round(float(((1 + dr[days]).prod() - 1) * 100), 2) if len(days) else None,
                    "spy_return_pct": round(float(((1 + sr[days].fillna(0)).prod() - 1) * 100), 2) if len(days) else None,
                    "trades": int(len(g)), "win_pct": round(float((pnl > 0).mean() * 100), 1) if len(g) else None,
                    "avg_r": round(float(r.mean()), 2) if len(g) else None,
                    "profit_factor": round(float(gains / losses), 2) if losses > 0 else None,
                    "pnl": round(float(pnl.sum()), 0) if len(g) else 0.0})
    return out


def main() -> None:
    rules = yaml.safe_load(G.RULES.read_text(encoding="utf-8"))
    params = yaml.safe_load(G.TUNABLE.read_text(encoding="utf-8"))
    if rules.get("costs"):  # 리허설은 과거를 처음부터 다시 돌리므로 비용을 전 기간에 적용 (실제 장부는 start_date 이후만)
        rules["costs"] = {**rules["costs"], "start_date": None}
    slip_bps = float((rules.get("costs") or {}).get("slippage_bps") or 0)
    c = load_candidates()
    if c.empty:
        print("추천 기록 없음 — 리허설 불가")
        return
    tickers = sorted(set(c["ticker"]))
    print(f"추천 기록 {len(c)}건, 신호일 {c['date'].nunique()}일, 종목 {len(tickers)}개 — 가격·실적일 받는 중")
    px = G.download(tickers)
    metas = {t: hist_meta(t) for t in tickers}
    start = c["date"].min()

    book_a, eq_a, dec_a = run(c, px, metas, rules, params, use_gate=True)
    book_b, eq_b, _ = run(c, px, metas, rules, params, use_gate=False)
    ma, mb, ms = metrics(eq_a, book_a, rules["account_usd"]), metrics(eq_b, book_b, rules["account_usd"]), spy_metrics(px, start)

    reasons = {}
    for f in dec_a.get("fails", pd.Series(dtype=str)).dropna().astype(str):
        for x in filter(None, f.split(" | ")):
            k = re.split(r"\s*[(:$\d]", x, maxsplit=1)[0].strip()
            k = {"주가": "최소 주가 미달", "거래대금": "거래대금 부족", "이미 보유·진입 대기 중": "중복 진입",
                 "하락장": "하락장 방어"}.get(k, k)
            reasons[k] = reasons.get(k, 0) + 1
    summary = {"updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "period": [start, px[G.BENCH].index[-1].strftime("%Y-%m-%d")], "n_candidates": int(len(c)),
               "n_signal_days": int(c["date"].nunique()), "holding_days": int(params["holding_days"]),
               "slippage_bps": slip_bps, "sizing": "현재 평가액 기준",
               "gated": ma, "ungated": mb, "spy": ms, "by_dept": by_dept(book_a),
               "by_market": by_market(book_a, eq_a, px[G.BENCH]["Close"], rules["account_usd"]),
               "n_tickets": int(len(dec_a)), "n_pass": int((dec_a["decision"] == "통과").sum()) if not dec_a.empty else 0,
               "top_reasons": sorted(reasons.items(), key=lambda kv: -kv[1])[:8]}

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    book_a.to_csv(OUT_DIR / "book_gated.csv", index=False)
    book_b.to_csv(OUT_DIR / "book_ungated.csv", index=False)
    eq_a.merge(eq_b, on="date", how="outer", suffixes=("_gated", "_ungated")).to_csv(OUT_DIR / "equity.csv", index=False)
    dec_a.to_csv(OUT_DIR / "decisions.csv", index=False)
    SUMMARY.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")

    f = lambda v, s="%": "–" if v is None else f"{v:+.2f}{s}" if isinstance(v, float) else str(v)
    lines = [f"# 과거 리허설 ({summary['period'][0]} ~ {summary['period'][1]})", "",
             f"추천 기록 {summary['n_candidates']}건, 신호일 {summary['n_signal_days']}일, 보유 {summary['holding_days']}거래일 기준.",
             "그날까지의 데이터만 보고 판정·진입·청산했습니다. 기간이 짧으면 참고용입니다.", "",
             f"수수료·슬리피지: 매수·매도 각 {slip_bps / 100:.2f}% 반영. 수량은 그날의 장부 평가액 기준.", "",
             "| 구분 | 수익률 | 실현 | 평가(보유 중) | 최대 낙폭 | 청산 거래 | 승률 | 평균 R | 손익비 | PF |", "|---|---|---|---|---|---|---|---|---|---|",
             *[f"| {nm} | {f(m['return_pct'])} | {f(m['realized_pct'])} | {f(m['unrealized_pct'])} | {f(m['mdd_pct'])} | {m['trades']} | "
               f"{m['win_pct'] if m['win_pct'] is not None else '–'}% | {m['avg_r'] if m['avg_r'] is not None else '–'} | "
               f"{m['payoff'] or '–'} | {m['profit_factor'] or '–'} |" for nm, m in (("게이트 적용", ma), ("게이트 없이", mb))],
             f"| SPY 보유 | {f(ms['return_pct'])} | – | – | {f(ms['mdd_pct'])} | – | – | – | – | – |", "",
             "실현 = 이미 청산한 거래의 손익, 평가 = 아직 보유 중인 종목의 평가손익. 승률·평균 R·손익비·PF는 청산한 거래만 계산합니다.",
             "손익비 = 평균 이익 ÷ 평균 손실, PF = 총이익 ÷ 총손실.", "",
             f"연환산(참고, {ma['days']}거래일): CAGR 게이트 적용 {f(ma['cagr_pct'])} / 게이트 없이 {f(mb['cagr_pct'])} / SPY {f(ms['cagr_pct'])}"
             f" · 칼마(CAGR÷|MDD|) {ma['calmar'] or '–'} / {mb['calmar'] or '–'} / {ms['calmar'] or '–'}"
             + (" — 기간이 60거래일보다 짧아 크게 흔들리는 값입니다." if ma["days"] < 60 else ""), "",
             f"티켓 {summary['n_tickets']}건 중 게이트 통과 {summary['n_pass']}건.", "", "## 자주 걸린 규칙", ""]
    lines += [f"- {k}: {n}회" for k, n in summary["top_reasons"]] or ["- 없음"]
    lines += ["", "## 부서별 (게이트 적용)", "", "| 부서 | 거래 | 승률 | 평균 R | 손익($) |", "|---|---|---|---|---|"]
    lines += [f"| {d['dept']} | {d['trades']} | {d['win_pct']}% | {d['avg_r']} | {d['pnl']:+,.0f} |" for d in summary["by_dept"]] or ["| – | – | – | – | – |"]
    lines += ["", "## 시장 국면별 (게이트 적용)", "",
              f"상승 = SPY가 {MARKET_MA}일선 위이고 {MARKET_LOOKBACK}거래일 수익률 +{MARKET_BAND:.0%} 이상, 하락 = {MARKET_MA}일선 아래이고 −{MARKET_BAND:.0%} 이하, 그 외 횡보.",
              "수익률은 그 국면에 속한 날들만 이은 값(전 거래일 종가 기준 국면), 거래는 신호일 국면 기준. 기록용이며 판정에 쓰지 않습니다.", "",
              "| 국면 | 거래일 | 계좌 수익률 | SPY 수익률 | 청산 거래 | 승률 | 평균 R | 손익비(PF) | 손익($) |", "|---|---|---|---|---|---|---|---|---|"]
    lines += [f"| {m['market']} | {m['days']} | {f(m['return_pct'])} | {f(m['spy_return_pct'])} | {m['trades']} | "
              f"{m['win_pct'] if m['win_pct'] is not None else '–'}% | {m['avg_r'] if m['avg_r'] is not None else '–'} | "
              f"{m['profit_factor'] or '–'} | {m['pnl']:+,.0f} |" for m in summary["by_market"]]
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[6:11]))


if __name__ == "__main__":
    main()
