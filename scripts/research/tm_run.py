"""일봉 Time Machine 실행 (AI 호출 없음, 비용 $0). 참고: Jakeschincariol/day-trader-skill trader-timemachine (MIT) — 코드는 새로 작성.

읽는 것: ledger/gate_log.csv, desk/candidates/*.csv, desk/features/, firm/ 규칙, data/research/trades.csv(기존 MAE/MFE 기록),
         depts/swing-lab · depts/chart-ai (부서 규칙 코드·실적일 캐시, 읽기 전용), 야후 일봉
쓰는 것: data/research/timemachine/ 와 docs/research/타임머신현황.md · 타임머신_카드.html 뿐. 게이트·장부·일일 업무는 건드리지 않는다.

한 번 적은 예측·채점 줄은 고치지 않는다 (덧붙이기만). 방법: docs/research/타임머신_방법.md
사용법: python scripts/research/tm_run.py        (저장소 맨 위 폴더에서)
"""
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import timemachine as TM  # noqa: E402
import tm_report as TR  # noqa: E402
import tm_sectors as SEC  # noqa: E402
import tm_setups as TS  # noqa: E402

G = TM.G
DATA = Path("data/research/timemachine")
TRADES = Path("data/research/trades.csv")
REPORT = Path("docs/research/타임머신현황.md")
CARD = Path("docs/research/타임머신_카드.html")
FEATURES = Path("desk/features")
UNIVERSE = Path("firm/universe.txt")
TM_START = "2026-11-04"      # 게이트 첫 신호일. 관망 후보는 이 날짜부터
PX_PAD_DAYS = 1550           # 가장 이른 신호일보다 이만큼(달력일) 앞에서부터 받는다: 과거 3년 + 200일선 준비 구간
RUN_COLS = ["run_utc", "px_start", "px_end_exclusive", "spy_last", "n_tickers", "lost", "n_new", "n_wait_px", "n_scored", "n_wait_score",
            "earnings_cache", "dept_code", "numpy", "blocked", "seconds"]
GROUP = {"통과": "승인", "거절": "거절"}


def read_jsonl(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


def append_jsonl(p: Path, rows: list[dict]) -> None:
    if rows:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def _s(v):
    return v if isinstance(v, str) and v else None


def gate_signals(log: pd.DataFrame) -> list[dict]:
    out = []
    for _, r in log.iterrows():
        d = str(r["signal_date"])
        out.append({"id": f"{d}-{r['ticker']}", "signal_date": d, "ticker": r["ticker"], "group": GROUP.get(r["decision"], str(r["decision"])),
                    "depts": _s(r.get("depts")), "sector": _s(r.get("sector")), "earnings": _s(r.get("earnings")), "fails": _s(r.get("fails")) or ""})
    return out


def watch_signals(cands: pd.DataFrame, log: pd.DataFrame, max_lag: int, start: str = TM_START) -> list[dict]:
    """관망: 부서 후보로 들어왔지만 티켓이 되지 못한 것 (후보 날짜 D ~ D+max_lag 거래일 안에 게이트 로그에 없는 종목)."""
    if cands.empty:
        return []
    c = cands.dropna(subset=["date", "ticker", "dept"]).copy()
    c["date"] = pd.to_datetime(c["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    c = c[c["date"].notna() & (c["date"] >= start)]
    logged: dict = {}
    for _, r in log.iterrows():
        logged.setdefault(r["ticker"], []).append(str(r["signal_date"]))
    out = []
    for (d, t), g in c.groupby(["date", "ticker"], sort=True):
        if any(0 <= int(np.busday_count(d, s)) <= max_lag for s in logged.get(t, [])):
            continue
        out.append({"id": f"{d}-{t}", "signal_date": d, "ticker": t, "group": "관망", "depts": ", ".join(sorted(set(g["dept"]))),
                    "sector": None, "earnings": None, "fails": ""})
    return out


def sector_map() -> dict:
    """본사 특징표 최신 파일의 섹터 (같은 섹터 종목 찾기용). 없으면 빈 dict."""
    files = sorted(f for f in FEATURES.glob("*.csv")) if FEATURES.exists() else []
    if not files:
        return {}
    df = pd.read_csv(files[-1])
    return dict(zip(df["ticker"], df["sector"])) if {"ticker", "sector"} <= set(df.columns) else {}


def frames(px, tickers: list[str]) -> dict:
    out = {}
    for t in tickers:
        try:
            df = pd.DataFrame({f: px[f][t] for f in ["Open", "High", "Low", "Close", "Volume", "Adj Close"] if f in px}).dropna()
        except KeyError:
            continue
        if not df.empty:
            out[t] = df
    return out


def fetch(tickers: list[str], start: str) -> tuple[dict, dict]:
    """시세 받기 — 새 호출을 만들지 않고 기존 연구 도구의 run.fetch 를 그대로 쓴다 (같은 야후 일봉, 배당 조정 안 한 실제 가격).
    다른 점은 하나: 같은 응답에 들어 있는 Adj Close 칸을 버리지 않는다 (과거 셋업 판정을 부서와 같은 수정주가로 하기 위함)."""
    import run as RUN   # 기존 연구 도구 (scripts/research/run.py)
    return RUN.fetch(tickers, start=start, frames=frames)


def peers_of(sig: dict, sectors: dict, universe: list[str]) -> list[str]:
    sec = sig.get("sector") or sectors.get(sig["ticker"])
    return [t for t in universe if sec and sectors.get(t) == sec and t != sig["ticker"]]


def asof_frame(adj_df: pd.DataFrame, raw_df: pd.DataFrame, day) -> pd.DataFrame:
    """수정주가 일봉을 신호일까지만 자르고, 신호일의 수정 종가 = 실제 종가가 되게 배율을 되돌린다 (신호일에 볼 수 있던 수정주가)."""
    a = adj_df[adj_df.index <= day]
    r = raw_df[raw_df.index <= day]
    if a.empty or r.empty or a.index[-1] != r.index[-1]:
        return a
    f = float(r["Close"].iloc[-1]) / float(a["Close"].iloc[-1])
    out = a.copy()
    out[["Open", "High", "Low", "Close"]] = a[["Open", "High", "Low", "Close"]] * f
    return out


def predict_new(todo: list[dict], px: dict, rules: dict, holding: int, earnings: dict | None, conds: dict, sectors: dict,
                universe: list[str], run_utc: str, n_paths: int = TM.N_PATHS) -> tuple[list[dict], list[str]]:
    """아직 예측 줄이 없는 신호를 예측한다. 신호일 일봉이 아직 없으면 건너뛰고 다음 실행으로 넘긴다. (순수 계산 — 시험이 이 함수를 부른다)"""
    spy = px.get(G.BENCH)
    if spy is None:
        return [], [s["id"] for s in todo]
    last = spy.index[-1]
    adj_cache: dict = {}

    def adj(t):
        if t not in adj_cache:
            adj_cache[t] = TS.adjusted(px[t]) if t in px else None
        return adj_cache[t]

    rows, wait = [], []
    for sig in sorted(todo, key=lambda s: (s["signal_date"], s["ticker"])):
        day, df = pd.Timestamp(sig["signal_date"]), px.get(sig["ticker"])
        if day > last or df is None or day not in df.index:
            wait.append(sig["id"])
            continue
        sig = dict(sig)
        sig["sector"] = sig.get("sector") or sectors.get(sig["ticker"])
        earn = None if earnings is None else earnings.get(sig["ticker"])
        mode = "daily" if day == last else "backfill"
        # 미래 참조 차단: 과거 실적일은 신호일까지만 넘긴다. '다음 실적일'은 게이트 로그(신호일에 적힌 값)만 믿고,
        # 캐시의 예정일은 그날 계산(daily)일 때만 쓴다 — 과거 재계산 때 지금 캐시를 쓰면 신호일에 몰랐던 일정이 섞인다 (그 경우 N/A)
        past = None if earn is None else [d for d in earn if pd.Timestamp(d) <= day]
        if sig.get("earnings") is None and earn and mode == "daily":
            nxt = [d for d in earn if pd.Timestamp(d) > day]
            sig["earnings"] = nxt[0].strftime("%Y-%m-%d") if nxt else None
        keys, note = TS.setup_of(sig, conds)
        hist = None
        if keys:
            sig["setup"] = " + ".join(keys)
            group = [t for t in [sig["ticker"]] + peers_of(sig, sectors, universe) if adj(t) is not None]
            spy_adj = adj(G.BENCH)
            if sig["ticker"] not in group or spy_adj is None:
                note = "N/A: 수정주가 일봉 없음"
            else:
                # 신호일까지만 자르고, 수정주가 배율도 신호일 기준으로 되돌린다 (신호일 뒤 배당이 과거 가격 수준을 바꾸지 않게)
                fr = {t: asof_frame(adj(t), px[t], day) for t in group}
                e_cut = None if earnings is None else {t: [d for d in earnings.get(t, []) if pd.Timestamp(d) <= day] for t in group}
                try:
                    mask, note = TS.combined_mask(keys, fr, group, asof_frame(spy_adj, px[G.BENCH], day)["Close"], e_cut)
                except Exception as ex:   # 부서 코드가 바뀌어 못 부르면 N/A 로 적고 계속 (추정 없음)
                    mask, note = None, f"N/A: 부서 규칙 코드 호출 실패 ({type(ex).__name__}: {ex})"[:200]
                if mask is not None:
                    pp = TM.plan_params(rules, holding, day + pd.Timedelta(days=1))
                    hist = TM.hist_replay(mask, fr, day, pp, sig["ticker"])
        rec = TM.predict(sig, df[df.index <= day], rules, holding, past, hist, note, n_paths)
        rows.append(rec | {"mode": mode, "run_utc": run_utc})
    return rows, wait


def score_new(preds: list[dict], done: set, px: dict, rules: dict, holding: int, trades: pd.DataFrame, run_utc: str) -> tuple[list[dict], int]:
    """끝난 거래를 채점한다. 기존 MAE/MFE 기록(trades.csv)에 같은 id 가 있으면 그 결과, 없으면 가상 결과. 반환: (채점 줄, 기다리는 건수)."""
    book_rows, asof = {}, None
    if not trades.empty:
        for _, r in trades.iterrows():
            book_rows[(r["book"], r["id"])] = r
        asof = pd.to_datetime(trades["asof"], errors="coerce").max()
    out, wait = [], 0
    for p in preds:
        if p["id"] in done or p.get("p_target_first") is None:
            continue
        df = px.get(p["ticker"])
        if df is None:
            wait += 1
            continue
        pp = TM.plan_params(rules, holding, pd.Timestamp(p["signal_date"]) + pd.Timedelta(days=1))
        virt = TM.replay(df, p["signal_date"], pp)
        book = {"승인": "V0", "거절": "REJ"}.get(p["group"])
        row = book_rows.get((book, p["id"])) if book else None
        res = None
        if row is not None:
            if row["status"] == "closed" and row.get("reason") in ("손절", "익절", "보유기간 만료"):
                kind = {"손절": "stop", "익절": "target", "보유기간 만료": "neither"}[row["reason"]]
                num = lambda k: (float(row[k]) if pd.notna(row.get(k)) else None)   # noqa: E731
                res = {"kind": kind, "R": num("r"), "exit_date": row["exit_date"], "mae_r": num("mae_r"), "mfe_r": num("mfe_r"), "src": f"research:{book}"}
            elif row["status"] == "cancelled":
                res = {"kind": "no_entry", "R": None, "exit_date": row.get("exit_date") if isinstance(row.get("exit_date"), str) else None,
                       "mae_r": None, "mfe_r": None, "src": f"research:{book}"}
        elif virt["status"] == "done":
            tracked = book and "중복" not in (p.get("fails") or "")   # 기존 연구 도구가 추적하는 신호인데 아직 그 날짜까지 안 온 경우는 기다린다
            if not tracked or (asof is not None and asof >= pd.Timestamp(virt["exit_date"])):
                res = {k: virt[k] for k in ("kind", "R", "exit_date", "mae_r", "mfe_r")} | {"src": "virtual"}
        if res is None:
            wait += 1
            continue
        # 보유 기간이 다 지나는 날 (휴장일 무시). 요약 통계는 이 날이 지난 신호만 센다 — 일찍 끝난 거래만 먼저 세면 손절·목표 쪽으로 치우친다
        mature = pd.bdate_range(pd.Timestamp(p["signal_date"]) + pd.tseries.offsets.BDay(1), periods=pp["holding"])[-1].strftime("%Y-%m-%d")
        rec = {"id": p["id"], "signal_date": p["signal_date"], "ticker": p["ticker"], "group": p["group"], "mode": p.get("mode"), **res,
               "mature_date": mature,
               "p_target_first": p["p_target_first"], "p_stop_first": p["p_stop_first"], "p_neither": p["p_neither"], "ev_R": p["ev_R"],
               "median_MAE_R": p["median_MAE_R"], "median_MFE_R": p["median_MFE_R"], "main": p.get("main"),
               "virt_kind": virt.get("kind"), "virt_R": virt.get("R"),
               "virt_match": (virt.get("kind") == res["kind"]) if virt["status"] == "done" and res["kind"] != "no_entry" else None}
        if res["kind"] != "no_entry":
            y = {k: float(res["kind"] == k) for k in ("target", "stop", "neither")}
            bt, bs, bn = (p["p_target_first"] - y["target"]) ** 2, (p["p_stop_first"] - y["stop"]) ** 2, (p["p_neither"] - y["neither"]) ** 2
            rec |= {"brier_target": round(bt, 6), "brier_stop": round(bs, 6), "brier_multi": round(bt + bs + bn, 6)}
            d0 = p.get("ev_R_d0")   # 초과 성과 = 실제 R − drift 0 기대값 (방법 5-1절)
            rec |= {"ev_R_d0": d0, "p_target_first_d0": p.get("p_target_first_d0"), "p_stop_first_d0": p.get("p_stop_first_d0"),
                    "excess_R": round(res["R"] - d0, 4) if res["R"] is not None and d0 is not None else None}
        out.append(rec | {"scored_utc": run_utc})
    return out, wait


def main() -> int:
    t0 = time.time()
    run_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rules = yaml.safe_load(G.RULES.read_text(encoding="utf-8"))
    holding = int(yaml.safe_load(G.TUNABLE.read_text(encoding="utf-8"))["holding_days"])
    log = G.read_csv(G.LOG)
    files = [f for f in G.CAND.glob("*.csv") if f.stat().st_size > 0] if G.CAND.exists() else []
    cands = pd.concat((pd.read_csv(f) for f in files), ignore_index=True) if files else pd.DataFrame()
    max_lag = int((rules.get("tickets") or {}).get("max_lag_bdays", 1))
    signals = (gate_signals(log) if not log.empty else []) + watch_signals(cands, log if not log.empty else pd.DataFrame(columns=["ticker", "signal_date"]), max_lag)
    preds = read_jsonl(DATA / "predictions.jsonl")
    scored = read_jsonl(DATA / "scored.jsonl")
    have, done = {p["id"] for p in preds}, {s["id"] for s in scored}
    todo = [s for s in signals if s["id"] not in have]
    open_preds = [p for p in preds if p["id"] not in done and p.get("p_target_first") is not None]

    sectors = sector_map()
    universe = [x.strip() for x in UNIVERSE.read_text(encoding="utf-8").splitlines() if x.strip() and not x.strip().startswith("#")] if UNIVERSE.exists() else []
    conds, earnings = TS.chart_conditions(), TS.earnings_cache()
    dept_code = [d for d, f in (("swing-lab", "swing-lab/common.py"), ("chart-ai", "chart-ai/conditions.py")) if (TS.DEPTS / f).exists()]
    need = {s["ticker"] for s in todo} | {p["ticker"] for p in open_preds}
    for s in todo:
        if TS.setup_of(s, conds)[0]:
            need |= set(peers_of(s, sectors, universe))
    first = min([s["signal_date"] for s in todo] + [p["signal_date"] for p in open_preds], default=None)
    blocked, rows, wait, new_scored, wait_sc, info, spy = "", [], [], [], 0, {"px_start": "", "px_end_exclusive": "", "lost": [], "n_tickers": 0}, None
    if first is None:
        blocked = "새로 예측하거나 채점할 신호 없음"
    else:
        start = (pd.Timestamp(first) - pd.Timedelta(days=PX_PAD_DAYS)).strftime("%Y-%m-%d")
        px, info = fetch(sorted(need), start)
        px, cut = G.drop_unsettled(px)
        spy = px.get(G.BENCH)
        print(f"시세 요청: start={info['px_start']}, end={info['px_end_exclusive']} (end 날짜는 포함되지 않음) · {info['n_tickers']}종목 · 못 받은 종목 {len(info['lost'])}")
        if spy is None:
            blocked = f"{G.BENCH} 시세를 받지 못함 — 아무것도 적지 않고 끝냄"
        else:
            rows, wait = predict_new(todo, px, rules, holding, earnings, conds, sectors, universe, run_utc)
            append_jsonl(DATA / "predictions.jsonl", rows)
            preds += rows
            trades = G.read_csv(TRADES)
            new_scored, wait_sc = score_new(preds, done, px, rules, holding, trades, run_utc)
            append_jsonl(DATA / "scored.jsonl", new_scored)
            scored += new_scored
            if earnings is None:
                blocked = "실적일 캐시(depts/swing-lab/data/earnings.csv) 없음 — 실적 봉 분리 없이 계산"
    run_row = {"run_utc": run_utc, **info, "lost": " ".join(info["lost"]), "spy_last": f"{spy.index[-1]:%Y-%m-%d}" if spy is not None else "",
               "n_new": len(rows), "n_wait_px": len(wait), "n_scored": len(new_scored), "n_wait_score": wait_sc,
               "earnings_cache": earnings is not None, "dept_code": " ".join(dept_code) or "없음", "numpy": np.__version__,
               "blocked": blocked, "seconds": round(time.time() - t0, 1)}
    DATA.mkdir(parents=True, exist_ok=True)
    fresh = not (DATA / "run_log.csv").exists()
    with (DATA / "run_log.csv").open("a", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=RUN_COLS, extrasaction="ignore", lineterminator="\n")
        if fresh:
            w.writeheader()
        w.writerow(run_row)
    asof = max((p["signal_date"] for p in preds), default=None)
    px_last = run_row["spy_last"] or max((r.get("spy_last") or "" for r in csv.DictReader((DATA / "run_log.csv").open(encoding="utf-8"))), default="") or None
    summary = TR.summarize(preds, scored, asof, px_last)
    (DATA / "summary.json").write_text(json.dumps(summary | {"run_utc": run_utc}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    text = TR.markdown(summary, preds, scored, run_row)
    # 섹터 기록 (관측용): 예측·채점과 무관. 실패해도 실행은 계속한다. 시세를 못 받은 실행(blocked)에서는 야후에 묻지 않는다
    try:
        cache = SEC.load(DATA / "sectors.json")
        known = {"gate_log": {r["ticker"]: r["sector"] for _, r in log.iterrows() if isinstance(r.get("sector"), str)} if not log.empty else {},
                 "features": sectors}
        stat = SEC.fill(cache, [p["ticker"] for p in preds if not p.get("sector")], known, run_utc, max_lookups=SEC.MAX_LOOKUPS if spy is not None else 0)
        if stat["added"]:
            SEC.save(DATA / "sectors.json", cache)
        text += "\n".join(SEC.markdown(SEC.composition(preds, cache), stat)) + "\n"
    except Exception as ex:
        text += f"\n## 신호일별 섹터 구성\n\nN/A (섹터 기록 실패: {type(ex).__name__})\n"
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(text, encoding="utf-8")
    CARD.write_text(TR.card_page(summary), encoding="utf-8")
    print(f"새 예측 {len(rows)}건 (시세 대기 {len(wait)}건) · 새 채점 {len(new_scored)}건 (대기 {wait_sc}건) · {run_row['seconds']}초"
          + (f" · {blocked}" if blocked else ""))
    for r in rows[:3]:
        print(json.dumps(r, ensure_ascii=False))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
