"""폴더형 대시보드용 새 데이터 (트레이딩 플로어·봇 법정·리스크·연구·비용·개발 로그·리그 계보).

이미 저장된 파일만 읽는다 (AI 호출·주문·외부 API 없음). 결과는 dashboard.py 가 기존 데이터와 같이
같은 방식(AES-GCM, PBKDF2)으로 암호화한다 — 이 모듈은 암호화를 건드리지 않는다.
각 함수는 dashboard.py 에서 @section 으로 감싸 한 구역 실패가 페이지 전체를 막지 않게 한다.
"""
import json
import math
import re
from pathlib import Path

import pandas as pd
import yaml

START_USD = 100000.0          # 법정 비교: 모든 곡선을 같은 시작 자금으로 맞춘다
FLOOR_DAYS = 15               # 날짜 슬라이더로 다시 볼 수 있는 플로어 과거 일수
FEAT_COLS = ["close", "ret_5", "ret_20", "rsi14", "dist_ma50", "dist_ma200", "off_52w_high", "rvol", "atr_pct",
             "fwd_pe", "pb", "rev_yoy", "fcf_margin", "net_debt_ebitda"]
STAFF = {"value": "가치", "momentum": "모멘텀", "news": "뉴스", "fundamental": "재무"}


def _num(x, nd=2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else round(x, nd)


def _csv(p) -> pd.DataFrame:
    p = Path(p)
    return pd.read_csv(p) if p.exists() and p.stat().st_size > 0 else pd.DataFrame()


def _yaml(p) -> dict:
    p = Path(p)
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}


def _s(v, n=None):
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    v = str(v)
    return v[:n] if n else v


def _api_usage() -> pd.DataFrame:
    u = _csv("ledger/api_usage.csv")
    if u.empty:
        return u
    prices = _yaml("firm/dashboard.yaml").get("prices_per_mtok", {})
    u["usd"] = [r.input_tokens / 1e6 * prices.get(r.model, {}).get("input", 0)
                + r.output_tokens / 1e6 * prices.get(r.model, {}).get("output", 0) for r in u.itertuples()]
    u["day"] = u["timestamp_utc"].astype(str).str[:10]
    return u


# ---------- 트레이딩 플로어 ----------
def floor() -> dict:
    reg = json.loads(Path("agents/registry.json").read_text(encoding="utf-8"))
    tun = _yaml("firm/tunable.yaml")
    u = _api_usage()
    month = pd.Timestamp.now(tz="UTC").strftime("%Y-%m")
    agent_files = sorted(Path("desk/agents").glob("*.csv"))[-FLOOR_DAYS:]
    days = []
    for f in agent_files:
        day = f.stem
        a = _csv(f)
        t = _csv(f"desk/tickets/{day}.csv")
        picks = {}
        for r in a.itertuples():
            picks.setdefault(r.dept, []).append({"ticker": r.ticker, "conf": _num(r.score / 100, 2),
                                                 "reason": _s(getattr(r, "reason", None), 220)})
        tickets = [{"ticker": r.ticker, "decision": r.decision, "composite": _num(r.composite, 3),
                    "fails": _s(r.fails), "warns": _s(r.warns), "depts": _s(r.depts)} for r in t.itertuples()] if not t.empty else []
        feats = {}
        fx = _csv(f"desk/features/{day}.csv")
        want = {p["ticker"] for v in picks.values() for p in v} | {x["ticker"] for x in tickets}
        if not fx.empty:
            for r in fx[fx["ticker"].isin(want)].to_dict("records"):
                feats[r["ticker"]] = {c: _num(r.get(c)) for c in FEAT_COLS if c in r}
        days.append({"date": day, "picks": picks, "tickets": tickets, "features": feats})

    # 에이전트별 마지막 실행·비용 (ledger/api_usage.csv, 시각은 UTC)
    def usage(job):
        g = u[u["job"] == job] if not u.empty else pd.DataFrame()
        if g.empty:
            return {"last_run_utc": None, "cost_month": 0.0, "cost_last": None, "calls_month": 0}
        last = g["timestamp_utc"].max()
        m = g[g["timestamp_utc"].astype(str).str.startswith(month)]
        return {"last_run_utc": str(last), "cost_month": _num(m["usd"].sum(), 4), "calls_month": int(len(m)),
                "cost_last": _num(g[g["timestamp_utc"] == last]["usd"].sum(), 4)}

    agents = []
    for a in reg["agents"]:
        if a["status"] == "retired":
            continue
        agents.append({"id": a["id"], "role": "analyst", "name": f"{STAFF.get(a['family'], a['family'])} 애널리스트",
                       "style": a["style"], "status": a["status"], **usage(f"analyst:{a['id']}")})
    # 규칙 데스크 (AI 없음, 비용 $0): 퀀트(특징표)·리스크(게이트)·컴플라이언스(거부권)·트레이더(가상 장부)
    feat = sorted(p.stem for p in Path("desk/features").glob("????-??-??.csv"))
    st = json.loads(Path("ledger/gate_state.json").read_text(encoding="utf-8")) if Path("ledger/gate_state.json").exists() else {}
    vet = _csv("desk/vetoes/earnings-ai.csv")
    book = _csv("ledger/shadow_book.csv")
    last_trade = None
    if not book.empty:
        d = pd.concat([book["entry_date"], book["exit_date"]]).dropna().astype(str)
        last_trade = d.max() if len(d) else None
    rules = {
        "quant": {"name": "퀀트", "style": "특징표 계산 (규칙)", "last_date": feat[-1] if feat else None,
                  "note": f"특징표 {len(feat)}일치"},
        "risk": {"name": "리스크", "style": "통제 게이트 (규칙)", "last_date": st.get("signal_date"),
                 "halted": bool(st.get("halted")), "reasons": st.get("reasons", []),
                 "regime": (st.get("regime") or {}).get("label")},
        "compliance": {"name": "컴플라이언스", "style": "거부권·실적일 규칙", "last_date": _s(vet["date"].max()) if not vet.empty else None,
                       "vetoes": [{"date": r.date, "ticker": r.ticker, "dept": r.dept} for r in vet.sort_values("date", ascending=False).head(12).itertuples()] if not vet.empty else []},
        "trader": {"name": "트레이더", "style": "가상 체결 (주문 없음)", "last_date": last_trade},
    }
    weights = {k[len("weight_"):]: _num(v, 3) for k, v in tun.items() if k.startswith("weight_")}

    # 하단 티커 띠: 최근 가상 주문 티켓 (진입·청산·손절) + 최신 뉴스 제목
    tape = []
    if not book.empty:
        for r in book.itertuples():
            if isinstance(r.entry_date, str) and pd.notna(r.entry):
                tape.append({"date": r.entry_date, "ticker": r.ticker, "kind": "진입", "px": _num(r.entry)})
            if isinstance(r.exit_date, str) and pd.notna(r.exit):
                tape.append({"date": r.exit_date, "ticker": r.ticker, "kind": _s(r.exit_reason) or "청산",
                             "px": _num(r.exit), "pnl": _num(r.pnl_usd, 0)})
    tape = sorted(tape, key=lambda x: x["date"], reverse=True)[:24]
    news = []
    nf = sorted(Path("desk/features").glob("*-news.json"))
    if nf:
        nd = json.loads(nf[-1].read_text(encoding="utf-8"))
        held = set(book.loc[book["status"] == "open", "ticker"]) if not book.empty else set()
        for tk in sorted(nd, key=lambda k: (k not in held, k)):
            for h in (nd[tk] or [])[:1]:
                news.append({"ticker": tk, "title": str(h)[:140]})
        news = news[:20]
    return {"days": days, "agents": agents, "rules": rules, "weights": weights,
            "min_composite": _num(tun.get("min_composite")), "top_n": tun.get("top_n"),
            "tape": tape, "news": news, "news_date": nf[-1].name[:10] if nf else None,
            "updated_utc": st.get("updated_utc")}


# ---------- 봇 법정: 비교할 장부 목록 ----------
def _metrics(curve: list[dict], trades: list[dict]) -> dict:
    eq = pd.Series([c["equity"] for c in curve], dtype=float)
    closed = [t for t in trades if t.get("pnl") is not None and t.get("status") != "open"]
    pnl = pd.Series([t["pnl"] for t in closed], dtype=float)
    rr = pd.Series([t["r"] for t in closed if t.get("r") is not None], dtype=float)
    rets = eq.pct_change().dropna()
    return {"total_ret_pct": _num((eq.iloc[-1] / eq.iloc[0] - 1) * 100) if len(eq) > 1 else None,
            "mdd_pct": _num(((eq / eq.cummax()) - 1).min() * 100) if len(eq) > 1 else None,
            "win_pct": _num((pnl > 0).mean() * 100, 1) if len(pnl) else None,
            "avg_r": _num(rr.mean()) if len(rr) else None, "n_trades": int(len(closed)),
            # 일간 수익률 10개 미만이면 Sharpe 는 의미가 없어 비움
            "sharpe": _num(rets.mean() / rets.std() * math.sqrt(252)) if len(rets) >= 10 and rets.std() > 0 else None,
            "n_days": int(len(eq))}


def _norm(curve: list[dict]) -> list[dict]:
    if not curve or not curve[0]["equity"]:
        return curve
    k = START_USD / curve[0]["equity"]
    return [{"date": c["date"], "equity": _num(c["equity"] * k)} for c in curve]


def _book_trades(df: pd.DataFrame, pnl="pnl_usd", r="r_multiple", reason="exit_reason") -> list[dict]:
    out = []
    for x in df.to_dict("records"):
        if not isinstance(x.get("entry_date"), str):
            continue
        out.append({"ticker": x.get("ticker"), "sector": _s(x.get("sector")), "signal": _s(x.get("signal_date") or x.get("signal")),
                    "status": _s(x.get("status")), "entry_date": x.get("entry_date"), "entry": _num(x.get("entry")),
                    "exit_date": _s(x.get("exit_date")), "exit": _num(x.get("exit")), "reason": _s(x.get(reason)),
                    "shares": _num(x.get("shares"), 0), "pnl": _num(x.get(pnl)), "r": _num(x.get(r)),
                    "mae_r": _num(x.get("mae_r")), "mfe_r": _num(x.get("mfe_r")), "depts": _s(x.get("depts")),
                    "note": _s(x.get("note"), 160)})
    return out


def court() -> dict:
    rules = _yaml("firm/gate_rules.yaml")
    cost_start = (rules.get("costs") or {}).get("start_date")
    cut = _yaml("firm/model_cutoffs.yaml")
    months = sorted(str(v.get("training_data_cutoff")) for v in cut.values() if isinstance(v, dict) and v.get("training_data_cutoff"))
    oos = (pd.Period(months[-1], "M") + 1).start_time.strftime("%Y-%m-%d") if months else None  # 학습 마감 다음 달 1일
    books = []

    def add(id_, label, group, kind, curve, trades, costs, note="", warn=None, boundary=None, start=None):
        # 장부 기록은 첫 거래일 '장 마감 뒤' 자산부터 있다 → 그 전 거래일에 시작 자금으로 한 점을 넣어 첫날 손익도 곡선에 담는다
        if start and curve:
            curve = [{"date": (pd.Timestamp(curve[0]["date"]) - pd.offsets.BDay(1)).strftime("%Y-%m-%d"), "equity": start}] + curve
        if len(curve) < 2:
            return
        books.append({"id": id_, "label": label, "group": group, "kind": kind, "curve": _norm(curve), "trades": trades,
                      "costs": costs, "note": note, "warn": warn, "boundary": boundary, "metrics": _metrics(curve, trades)})

    eq = _csv("ledger/shadow_equity.csv")
    if not eq.empty:
        add("live", "현행 규칙 (공식 섀도 장부)", "현행", "섀도",
            [{"date": str(r.date), "equity": float(r.equity)} for r in eq.itertuples()],
            _book_trades(_csv("ledger/shadow_book.csv")),
            f"부분 반영: {cost_start} 이후 체결만 수수료·슬리피지 반영", "지금 실제로 돌고 있는 게이트 규칙", start=float(rules.get("account_usd") or START_USD))
    bd, tr = _csv("data/research/books_daily.csv"), _csv("data/research/trades.csv")
    vdesc = {"V0": "현행 규칙 재계산 (대조용)", "V1": "종목당 12% + 현금 한도, 초과 시 수량 축소 (승인안)",
             "V2": "종목당 12%만", "V3": "종목당 12% + 현금 한도, 초과 시 거절"}
    if not bd.empty:
        for b, g in bd.groupby("book"):
            t = tr[tr["book"] == b] if not tr.empty else pd.DataFrame()
            add(f"alt:{b}", f"대안 규칙 {b}", "대안 규칙 (그림자 장부)", "섀도",
                [{"date": str(r.date), "equity": float(r.equity)} for r in g.sort_values("date").itertuples()],
                _book_trades(t, pnl="pnl", r="r", reason="reason") if not t.empty else [],
                f"부분 반영: {cost_start} 이후 체결만", vdesc.get(b, ""), start=float(rules.get("account_usd") or START_USD))
    re_eq = _csv("ledger/rehearsal/equity.csv")
    if not re_eq.empty:
        for col, bk, lab, note, warn in [
                ("equity_gated", "book_gated", "리허설: 게이트 적용", "과거 실전 추천을 하루씩 재생", None),
                ("equity_ungated", "book_ungated", "리허설: 게이트 없이", "같은 추천을 전부 매수",
                 "게이트 미적용 장부는 현금이 음수인 상태로 계산됨 (현금 한도 없음) — 비교 숫자는 참고만")]:
            c = re_eq[["date", col]].dropna()
            add(f"rh:{col[7:]}", lab, "과거 리허설", "백테스트",
                [{"date": str(r[0]), "equity": float(r[1])} for r in c.itertuples(index=False)],
                _book_trades(_csv(f"ledger/rehearsal/{bk}.csv")), "전 기간 반영", note, warn, oos, start=float(rules.get("account_usd") or START_USD))
    # 애널리스트 추천 채점 → 추천 1건당 같은 금액을 넣었다고 가정한 단순 곡선 (보유 기간 겹침 무시)
    ev = (_yaml("firm/limits.yaml").get("evolution") or {})
    h = int(ev.get("horizon", 10))
    stake = START_USD / 10
    sc = _csv("ledger/agent_scores.csv")
    reg = {a["id"]: a for a in json.loads(Path("agents/registry.json").read_text(encoding="utf-8"))["agents"]}
    if not sc.empty and f"ret_{h}" in sc:
        sc = sc.dropna(subset=[f"ret_{h}"]).copy()
        sc["exit"] = (pd.to_datetime(sc["date"]) + pd.offsets.BDay(h)).dt.strftime("%Y-%m-%d")
        for aid, g in sc.groupby("dept"):
            g = g.sort_values("exit")
            pnl = g[f"ret_{h}"] / 100 * stake
            curve = [{"date": g["date"].min(), "equity": START_USD}] + [
                {"date": d, "equity": START_USD + v} for d, v in pnl.groupby(g["exit"]).sum().cumsum().items()]
            trades = [{"ticker": r.ticker, "signal": r.date, "status": "closed", "entry_date": r.date, "exit_date": r.exit,
                       "pnl": _num(getattr(r, f"ret_{h}") / 100 * stake), "r": None, "reason": f"{h}일 보유 종료",
                       "note": f"SPY 대비 {_num(getattr(r, f'ex_{h}'))}%p, 점수 {_num(r.score, 0)}"} for r in g.itertuples()]
            a = reg.get(aid, {})
            add(f"agent:{aid}", f"애널리스트 {a.get('style', aid)}", "애널리스트", "섀도", curve, trades,
                "미반영 (추천 채점, 체결 비용 없음)", f"추천 1건당 ${stake:,.0f} 가정, {h}일 보유. 보유 기간 겹침은 무시한 단순 합")
    return {"books": books, "start_usd": START_USD, "oos_start": oos,
            "default": ["live", "alt:V1"] if any(b["id"] == "alt:V1" for b in books) else [b["id"] for b in books[:2]]}


# ---------- 애널리스트 리그 계보 ----------
def league() -> dict:
    reg = json.loads(Path("agents/registry.json").read_text(encoding="utf-8"))
    nodes = [{"id": a["id"], "parent": None if str(a.get("parent")) in ("None", "") else a.get("parent"),
              "family": a.get("family"), "style": a.get("style"), "status": a["status"], "created": a.get("created"),
              "retired": a.get("retired"), "why": _s(a.get("retired_reason") or a.get("change_summary") or a.get("rationale"), 160)}
             for a in reg["agents"]]
    return {"nodes": nodes, "fission": reg.get("fission_log", [])[-6:][::-1]}


# ---------- 리스크 ----------
def risk() -> dict:
    rules = _yaml("firm/gate_rules.yaml")
    rk = rules.get("risk") or {}
    st = json.loads(Path("ledger/gate_state.json").read_text(encoding="utf-8")) if Path("ledger/gate_state.json").exists() else {}
    equity = float(st.get("equity") or rules.get("account_usd") or START_USD)
    b = _csv("ledger/shadow_book.csv")
    sectors, open_risk, n_open = {}, 0.0, 0
    if not b.empty:
        op = b[b["status"] == "open"]
        n_open = int(len(op))
        for r in op.itertuples():
            px = r.last if pd.notna(r.last) else r.entry
            s = sectors.setdefault(r.sector if isinstance(r.sector, str) else "기타", {"value": 0.0, "n": 0})
            s["value"] += float(px) * float(r.shares)
            s["n"] += 1
            open_risk += max(0.0, (float(px) - float(r.stop)) * float(r.shares))
    sec = [{"sector": k, "pct": _num(v["value"] / equity * 100, 1), "n": v["n"]} for k, v in sorted(sectors.items())]
    limits = [
        {"name": "보유 종목 수", "used": n_open, "cap": rk.get("max_positions"), "unit": "개"},
        {"name": "열린 손실 위험", "used": _num(open_risk / equity * 100), "cap": rk.get("max_open_risk_pct"), "unit": "%"},
        {"name": "한 섹터 최대 보유", "used": max([s["n"] for s in sec], default=0), "cap": rk.get("max_per_sector"), "unit": "개"},
        {"name": "투자 비중", "used": _num(sum(v["value"] for v in sectors.values()) / equity * 100, 1), "cap": 100, "unit": "%"},
    ]
    cl = _csv("data/research/stops_cluster.csv")
    clusters = [{"date": r.date, "ticker": r.ticker, "sector": r.sector, "pnl": _num(r.pnl_usd, 0), "ret": _num(r.ret_pct),
                 "spy": _num(r.spy_ret_pct), "verdict": _s(r.sector_limit_verdict, 120)} for r in cl.itertuples()] if not cl.empty else []
    corr = None
    p = Path("data/research/corr_daily.jsonl")
    if p.exists():
        lines = [l for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
        if lines:
            c = json.loads(lines[-1])
            corr = {"date": c.get("date"), "n_held": c.get("n_held"), "window": c.get("window"),
                    "matrix": c.get("matrix"), "high_pairs": c.get("high_pairs"), "clusters": c.get("clusters")}
    tr = _csv("data/research/trades.csv")
    mm = []
    if not tr.empty:
        v0 = tr[(tr["book"] == "V0") & tr["mae_r"].notna()]
        mm = [{"ticker": r.ticker, "mae_r": _num(r.mae_r), "mfe_r": _num(r.mfe_r), "exit_r": _num(r.exit_r),
               "status": r.status, "reason": _s(r.reason)} for r in v0.itertuples()]
    return {"equity": _num(equity), "sectors": sec, "limits": limits, "clusters": clusters, "corr": corr, "mae_mfe": mm}


# ---------- 연구 ----------
def research() -> dict:
    rej, rd = _csv("data/research/rejected.csv"), _csv("data/research/rejected_daily.csv")
    rows = []
    if not rej.empty:
        last = rd.sort_values("date").groupby("id").tail(1).set_index("id") if not rd.empty else pd.DataFrame()
        for r in rej.sort_values("signal_date", ascending=False).itertuples():
            x = last.loc[r.id] if not last.empty and r.id in last.index else None
            rows.append({"date": r.signal_date, "ticker": r.ticker, "sector": _s(r.sector), "cats": _s(r.cats),
                         "fails": _s(r.fails, 140), "status": _s(x["status"]) if x is not None else None,
                         "pnl": _num(x["pnl_usd"], 0) if x is not None else None, "r": _num(x["r"]) if x is not None else None,
                         "asof": _s(x["date"]) if x is not None else None})
    bd = _csv("data/research/books_daily.csv")
    books = []
    if not bd.empty:
        for b, g in bd.sort_values("date").groupby("book"):
            r = g.iloc[-1]
            books.append({"book": b, "date": r["date"], "equity": _num(r["equity"]), "ret": _num(r["ret_pct"]),
                          "mdd": _num(r["mdd_pct"]), "cash_min": _num(g["cash_min_to_date"].min()),
                          "v0_ok": bool(r["v0_ok"]) if pd.notna(r["v0_ok"]) else None})
    tm = Path("data/research/timemachine/summary.json")
    tms = json.loads(tm.read_text(encoding="utf-8")) if tm.exists() else None
    if tms:
        tms = {"asof": tms.get("asof"), "groups": tms.get("groups")}
    return {"rejected": rows[:60], "n_rejected": len(rows), "books": books, "timemachine": tms}


# ---------- 비용·실행 ----------
def ops() -> dict:
    u = _api_usage()
    daily = []
    if not u.empty:
        u["grp"] = u["job"].astype(str).str.split(":").str[0]
        p = u.pivot_table(index="day", columns="grp", values="usd", aggfunc="sum").fillna(0)
        daily = [{"date": d, "total": _num(row.sum(), 4), **{k: _num(v, 4) for k, v in row.items()}} for d, row in p.tail(60).iterrows()]
    cfg = _yaml("firm/dashboard.yaml")
    tokens = [{"date": str(r["date"]), "title": r.get("title")} for r in cfg.get("reminders", []) or [] if "만료" in str(r.get("title", ""))]
    return {"cost_daily": daily, "tokens": tokens}


# ---------- 개발 로그 (문서의 표를 그대로 옮김) ----------
def _md_tables(path: Path, limit=40) -> list[dict]:
    if not path.exists():
        return []
    out, head, cur = [], None, None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            head, cur = line.lstrip("# ").strip(), None
        elif line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if cur is None:
                cur = {"title": head, "header": cells, "rows": []}
                out.append(cur)
            elif not all(re.fullmatch(r":?-+:?", c) for c in cells):
                cur["rows"].append([re.sub(r"\*\*", "", c)[:220] for c in cells])
        else:
            cur = None
    for t in out:
        t["rows"] = t["rows"][:limit]
    return out


def devlog() -> dict:
    wait = Path("docs/승인_대기.md")
    upd = None
    if wait.exists():
        m = re.search(r"마지막 갱신:\s*(.+)", wait.read_text(encoding="utf-8"))
        upd = m.group(1).strip() if m else None
    return {"approval": _md_tables(wait), "approval_updated": upd, "auto": _md_tables(Path("docs/자동변경_로그.md"))}


# ---------- 부서별 손익 귀속·행동 로그 (2026-12-05) ----------
# 표시 전용. 장부·게이트를 읽기만 하고 가중치·판정에 쓰지 않는다.
EXIT_TAG = {"손절": "SL", "익절": "TP", "목표": "TP", "보유기간 만료": "TIME"}


def _depts(x) -> list[str]:
    s = _s(x) or ""
    return [d.strip() for d in s.replace("|", ",").split(",") if d.strip()]


def attrib() -> dict:
    """부서별 손익 귀속 — 성과 귀속 리포트(scripts/attribution.py)와 같은 계산을 그대로 쓴다 (비용 반영 후)."""
    import attribution as A
    r = A.build()
    return {"depts": r["depts"], "total": r["total"], "flagged_total": r.get("flagged_total"),
            "n_flagged": len(r["flagged"]), "small_n": A.SMALL_N}


def actlog(limit: int = 300) -> dict:
    """행동 로그 — 누가(부서·게이트·장부) 무엇을 왜 했는지 시간순으로. 태그: PASS·VETO(게이트) / BUY / TP·SL·TIME(청산)."""
    rows = []
    g = _csv("ledger/gate_log.csv")
    for r in g.to_dict("records"):
        dec = _s(r.get("decision")) or ""
        rows.append({"date": (_s(r.get("signal_date")) or "")[:10], "depts": _depts(r.get("depts")), "ticker": _s(r.get("ticker")),
                     "actor": "게이트", "action": "게이트 " + dec, "tag": "PASS" if dec == "통과" else "VETO" if dec == "거절" else dec,
                     "why": _s(r.get("fails") if dec == "거절" else r.get("warns"), 200), "pnl": None, "r": None, "o": 0})
    b = _csv("ledger/shadow_book.csv")
    for r in b.to_dict("records"):
        base = {"depts": _depts(r.get("depts")), "ticker": _s(r.get("ticker")), "actor": "섀도 장부"}
        st = _s(r.get("status"))
        if st == "pending":
            rows.append({**base, "date": (_s(r.get("signal_date")) or "")[:10], "action": "체결 대기", "tag": "WAIT",
                         "why": "다음 거래일 시가 체결 예정", "pnl": None, "r": None, "o": 1})
        if _s(r.get("entry_date")) and _num(r.get("entry")) is not None:
            rows.append({**base, "date": _s(r.get("entry_date"))[:10], "action": "가상 매수", "tag": "BUY",
                         "why": f"신호일 {(_s(r.get('signal_date')) or '')[:10]}", "pnl": None, "r": None, "o": 1})
        if st == "closed" and _s(r.get("exit_date")):
            why = _s(r.get("exit_reason")) or ""
            rows.append({**base, "date": _s(r.get("exit_date"))[:10], "action": "가상 청산", "tag": EXIT_TAG.get(why, "EXIT"),
                         "why": why, "pnl": _num(r.get("pnl_usd")), "r": _num(r.get("r_multiple")), "o": 2})
    rows.sort(key=lambda x: (x["date"], x["o"], x["ticker"] or ""), reverse=True)
    for x in rows:
        x.pop("o")
    tags = {}
    for x in rows:
        tags[x["tag"]] = tags.get(x["tag"], 0) + 1
    return {"rows": rows[:limit], "n": len(rows), "tags": tags, "depts": sorted({d for x in rows for d in x["depts"]})}
