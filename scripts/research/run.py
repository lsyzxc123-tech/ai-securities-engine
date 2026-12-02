"""연구용 읽기 전용 도구 4종 실행 (AI 호출 없음, 비용 $0).

  1) 거절 종목 추적  2) 대안 규칙 그림자 장부 (V0~V3)  3) 동시 손절·상관 분석  4) MAE/MFE 기록

읽는 것: ledger/gate_log.csv, ledger/shadow_equity.csv, firm/gate_rules.yaml, firm/tunable.yaml, 야후 일봉(배당 조정 안 함)
쓰는 것: data/research/ (자료), docs/research/연구현황.md (보고서). 게이트·장부·대시보드는 건드리지 않는다.

날짜 확정 규칙: 한 번 처리한 날짜는 다시 계산하지 않는다. 상태(data/research/state.json)에서 이어서 새 날짜만 처리하고,
날짜별 자료는 파일 끝에 덧붙이기만 한다. 처음 실행 때 처리한 날짜는 '과거 재계산(backfill)', 그 뒤는 '매일 추가(daily)'로 표시한다.

사용법: python scripts/research/run.py        (저장소 맨 위 폴더에서)
"""
import csv
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import corr as C  # noqa: E402
import engine as E  # noqa: E402
import report as R  # noqa: E402

G = E.G
DATA = Path("data/research")
REPORT = Path("docs/research/연구현황.md")
PX_START = "2025-08-01"   # 고정 시작일 (ATR·60일 상관·200일선에 충분). 실행마다 같은 구간을 받는다

DAILY_COLS = ["date", "book", "equity", "ret_pct", "mdd_pct", "cash_after_entries", "cash_close", "cash_min_to_date", "n_open",
              "invested", "ledger_equity", "diff_pp", "v0_ok", "mode", "px_warn", "run_utc"]
DECISION_COLS = ["signal_date", "ticker", "book", "decision", "fails", "shares_plan", "log_decision", "rejudge_same", "judged_on", "mode"]
REJ_DAILY_COLS = ["date", "id", "ticker", "status", "close", "pnl_usd", "r", "mode"]
STOP_COLS = ["date", "ticker", "sector", "pnl_usd", "ret_pct", "spy_ret_pct", "etf", "etf_ret_pct", "beta", "pairs", "window",
             "sector_counts", "sector_limit_verdict", "mode"]
RUN_COLS = ["run_utc", "px_start", "px_end_exclusive", "spy_first", "spy_last", "n_tickers", "lost", "cut_unsettled",
            "first_day", "last_day", "days", "blocked", "seconds"]
TRADE_COLS = ["book", "id", "ticker", "sector", "signal", "status", "entry_date", "entry", "stop", "target", "shares", "rule_shares",
              "risk_usd", "exit_date", "exit", "reason", "pnl", "r", "last_close", "last_date", "unrealized", "mae_pct", "mae_r",
              "mae_date", "mfe_pct", "mfe_r", "mfe_date", "exit_r", "giveback_r", "giveback_pct", "both_hit", "anchor", "note", "asof"]


def new_state() -> dict:
    return {"version": 1, "last_date": None, "backfill_end": None, "judged": [], "rules_hash": None,
            "books": {k: E.new_book() for k in E.POLICIES}, "rej": {"book": E.new_book(), "signals": []}}


def fetch(tickers: list[str], start: str = PX_START, end: str | None = None, frames=None) -> tuple[dict, dict]:
    """야후 일봉 (배당 조정 안 한 실제 가격). end 는 포함되지 않으므로 '미국 동부 오늘 + 1일'을 준다.

    frames: 받은 표를 종목별 일봉으로 나누는 함수 (기본 = 게이트 G._frames). Time Machine 이 Adj Close 칸도 같이 쓰려고 넘긴다.
    """
    frames = frames or G._frames
    import yfinance as yf
    tickers = sorted(set(tickers) | {G.BENCH})
    end = end or (datetime.now(ZoneInfo("America/New_York")).date() + timedelta(days=1)).isoformat()
    kw = dict(start=start, end=end, auto_adjust=False, progress=False, group_by="column")
    px = yf.download(tickers, **kw)
    out = {} if px is None or px.empty else frames(px, tickers)
    for _ in range(2):   # 묶음에서 빠진 종목은 한 종목씩 다시 (게이트 download 와 같은 방식)
        for t in [t for t in tickers if t not in out]:
            try:
                one = yf.download([t], **kw)
                if one is not None and not one.empty:
                    out.update(frames(one, [t]))
            except Exception as ex:
                print(f"  시세 다시 받기 실패: {t} ({type(ex).__name__})")
    return out, {"px_start": start, "px_end_exclusive": end, "lost": [t for t in tickers if t not in out], "n_tickers": len(tickers)}


def wanted(state: dict, log: pd.DataFrame) -> list[str]:
    """받아야 할 종목: 진행 중인 거래 + 아직 판정 안 한 티켓 + SPY + 섹터 ETF."""
    live = {t["ticker"] for b in list(state["books"].values()) + [state["rej"]["book"]] for t in b["trades"] if t["status"] in ("open", "pending")}
    done = set(state["judged"])
    new = {r["ticker"] for _, r in log.iterrows() if f"{r['signal_date']}|{r['ticker']}" not in done}
    return sorted(live | new | {G.BENCH} | set(C.SECTOR_ETF.values()))


def process(state: dict, log: pd.DataFrame, ledger_eq: dict, px: dict, rules: dict, holding: int, run_utc: str) -> dict:
    """새 날짜만 하루씩 처리한다. 반환: 파일에 덧붙일 줄들. (시세·파일을 직접 만지지 않는 순수 계산 — 시험이 이 함수를 부른다)"""
    account = float(rules["account_usd"])
    out = {"daily": [], "decisions": [], "rej_daily": [], "stops": [], "corr": [], "blocked": "", "days": []}
    if G.BENCH not in px or log.empty:
        out["blocked"] = f"{G.BENCH} 시세 또는 게이트 로그 없음"
        return out
    log = log.copy()
    log["signal_date"] = log["signal_date"].astype(str)
    idx = px[G.BENCH].index
    first_sig = pd.Timestamp(log["signal_date"].min())
    first_led = pd.Timestamp(min(ledger_eq)) if ledger_eq else None
    last = pd.Timestamp(state["last_date"]) if state["last_date"] else None
    first_run = state["last_date"] is None
    cost_start = (rules.get("costs") or {}).get("start_date")
    todo = [d for d in idx if d >= first_sig and (last is None or d > last)]
    limit = int(rules["risk"]["max_per_sector"])
    for n, day in enumerate(todo):
        ds = day.strftime("%Y-%m-%d")
        if ds not in ledger_eq and not (first_led is None or day < first_led):
            out["blocked"] = f"{ds}: 실제 장부에 그날 자산 줄이 아직 없음 (일일 업무 뒤에 다시 실행)"
            break
        books = list(state["books"].values()) + [state["rej"]["book"]]
        live = sorted({t["ticker"] for b in books for t in b["trades"] if t["status"] in ("open", "pending")})
        late = [t for t in live if px.get(t) is None or (day not in px[t].index and px[t].index[-1] < day)]
        if late:   # 그날 일봉이 아직 없는 종목이 있다 → 추정하지 않고 그날부터 멈춘다
            out["blocked"] = f"{ds}: 일봉이 아직 없는 종목 {', '.join(late)} (다음 실행에서 처리)"
            break
        mode = "backfill" if first_run else ("daily" if n == len(todo) - 1 else "catchup")
        v0 = state["books"]["V0"]
        v0_prev = v0["equity"][-1][1] if v0["equity"] else account
        rows = {}
        for name, pol in E.POLICIES.items():
            rows[name] = E.step_book(state["books"][name], pol, day, px, rules, holding)
        led = ledger_eq.get(ds)
        v0_eq = rows["V0"]["equity"]
        diff = round((v0_eq - led) / account * 100, 4) if v0_eq is not None and led is not None else None
        ok = diff is not None and abs(diff) <= E.V0_TOL_PP
        for name, row in rows.items():
            if row["equity"] is None:
                continue
            out["daily"].append(row | {"book": name, "ledger_equity": led if name == "V0" else "", "diff_pp": diff if name == "V0" else "",
                                       "v0_ok": ok, "mode": mode, "run_utc": run_utc})
        # 기능 1: 거절 종목 가상 장부 (종목끼리 서로 영향 없음. 수량 기준 평가액은 V0 와 같게)
        eq_base = account if (cost_start and day < pd.Timestamp(str(cost_start))) else v0_prev
        E.step_book(state["rej"]["book"], {}, day, px, rules, holding, eq_base_override=eq_base)
        for t in state["rej"]["book"]["trades"]:
            if t["last_date"] == ds:
                p = E.pnl_of(t)
                out["rej_daily"].append({"date": ds, "id": t["id"], "ticker": t["ticker"], "status": t["status"], "close": t["last_close"],
                                         "pnl_usd": round(p, 2), "r": round(p / t["risk_usd"], 2) if t["risk_usd"] else "", "mode": mode})
        # 기능 3: 동시 손절 (V0 = 실제 장부를 실제 가격으로 따라간 장부) + 보유 종목 상관
        stopped = [t for t in v0["trades"] if t["exit_date"] == ds and t["reason"] == "손절"]
        if len(stopped) >= 2:
            ev = C.multi_stop(day, stopped, px, limit)
            for x in ev["tickers"]:
                out["stops"].append({"date": ds, "ticker": x["ticker"], "sector": x["sector"], "pnl_usd": x["pnl"], "ret_pct": x["ret_pct"],
                                     "spy_ret_pct": ev["spy_ret_pct"], "etf": x["etf"], "etf_ret_pct": x["etf_ret_pct"], "beta": x["beta"],
                                     "pairs": "; ".join(f"{p['a']}-{p['b']} {'N/A' if p['corr'] is None else p['corr']}" for p in ev["pairs"]),
                                     "window": ev["window"], "sector_counts": json.dumps(ev["sector_counts"], ensure_ascii=False),
                                     "sector_limit_verdict": ev["sector_limit_verdict"], "mode": mode})
        held = [t for t in v0["trades"] if t["status"] == "open"]
        if held:
            out["corr"].append(C.holdings(day, held, px, limit) | {"mode": mode})
        # 판정: 그날까지의 신호 중 아직 판정 안 한 티켓 (로그 순서대로)
        done = set(state["judged"])
        new = [r for _, r in log.iterrows() if r["signal_date"] <= ds and f"{r['signal_date']}|{r['ticker']}" not in done]
        if new:
            for name, pol in E.POLICIES.items():
                for rec in E.judge_signals(state["books"][name], name, pol, new, rules):
                    out["decisions"].append(rec | {"judged_on": ds, "mode": mode})
            for r in new:
                state["judged"].append(f"{r['signal_date']}|{r['ticker']}")
                if r["decision"] != "거절":
                    continue
                cats = E.categories(r.get("fails"))
                sig = {"id": f"{r['signal_date']}-{r['ticker']}", "signal_date": r["signal_date"], "ticker": r["ticker"],
                       "sector": r.get("sector") if isinstance(r.get("sector"), str) else None, "cats": cats, "mode": mode,
                       "fails": r.get("fails") if isinstance(r.get("fails"), str) else ""}
                t = E.new_trade(r)
                if E.DUP in cats:
                    sig["virtual"] = "제외 (중복)"
                elif t["plan_px"] is None or px.get(r["ticker"]) is None:
                    sig["virtual"] = "N/A (시세·계획 값 없음)"
                else:
                    sig["virtual"] = "가상 진입"
                    state["rej"]["book"]["trades"].append(t)
                state["rej"]["signals"].append(sig)
        state["last_date"] = ds
        out["days"].append(ds)
    if first_run and out["days"]:
        state["backfill_end"] = out["days"][-1]
    return out


def trade_rows(state: dict) -> list[dict]:
    rows = []
    for name, b in list(state["books"].items()) + [("REJ", state["rej"]["book"])]:
        for t in b["trades"]:
            rows.append({"book": name, **{k: t.get(k) for k in TRADE_COLS if k in t},
                         "unrealized": round(E.pnl_of(t), 2) if t["status"] == "open" else "", **E.excursions(t), "asof": state["last_date"]})
    return rows


def append_csv(path: Path, cols: list[str], rows: list[dict]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
        if fresh:
            w.writeheader()
        w.writerows({c: ("" if r.get(c) is None else r.get(c)) for c in cols} for r in rows)


def save(state: dict, out: dict, run_row: dict, data: Path = DATA) -> None:
    append_csv(data / "books_daily.csv", DAILY_COLS, out["daily"])
    append_csv(data / "decisions.csv", DECISION_COLS, out["decisions"])
    append_csv(data / "rejected_daily.csv", REJ_DAILY_COLS, out["rej_daily"])
    append_csv(data / "stops_cluster.csv", STOP_COLS, out["stops"])
    append_csv(data / "run_log.csv", RUN_COLS, [run_row])
    if out["corr"]:
        with (data / "corr_daily.jsonl").open("a", encoding="utf-8") as fh:
            fh.writelines(json.dumps(c, ensure_ascii=False) + "\n" for c in out["corr"])
    # 현재 상태판 (보유 중인 거래는 매일 갱신, 청산된 거래는 그대로): 거래 목록과 거절 신호 목록
    pd.DataFrame(trade_rows(state), columns=TRADE_COLS).to_csv(data / "trades.csv", index=False)
    pd.DataFrame([s | {"cats": " | ".join(s["cats"])} for s in state["rej"]["signals"]],
                 columns=["id", "signal_date", "ticker", "sector", "cats", "fails", "virtual", "mode"]).to_csv(data / "rejected.csv", index=False)
    (data / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> int:
    t0 = time.time()
    run_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rules = yaml.safe_load(G.RULES.read_text(encoding="utf-8"))
    holding = int(yaml.safe_load(G.TUNABLE.read_text(encoding="utf-8"))["holding_days"])
    log = G.read_csv(G.LOG)
    led = G.read_csv(G.EQUITY)
    ledger_eq = dict(zip(led["date"].astype(str), led["equity"].astype(float))) if not led.empty else {}
    sp = DATA / "state.json"
    state = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else new_state()
    h = hashlib.sha256(G.RULES.read_bytes() + G.TUNABLE.read_bytes()).hexdigest()[:12]
    rules_changed = state["rules_hash"] not in (None, h)
    state["rules_hash"] = h
    px, info = fetch(wanted(state, log))
    px, cut = G.drop_unsettled(px)
    spy = px.get(G.BENCH)
    print(f"시세 요청: start={info['px_start']}, end={info['px_end_exclusive']} (end 날짜는 포함되지 않음), 배당 조정 안 함")
    print(f"받은 시세: {G.BENCH} {spy.index[0]:%Y-%m-%d} ~ {spy.index[-1]:%Y-%m-%d}" if spy is not None else "받은 시세: SPY 없음")
    print(f"못 받은 종목: {', '.join(info['lost']) or '없음'} · 확정 전이라 뺀 오늘 일봉: {len(cut)}종목")
    out = process(state, log, ledger_eq, px, rules, holding, run_utc)
    run_row = {"run_utc": run_utc, **info, "lost": " ".join(info["lost"]), "cut_unsettled": len(cut),
               "spy_first": f"{spy.index[0]:%Y-%m-%d}" if spy is not None else "", "spy_last": f"{spy.index[-1]:%Y-%m-%d}" if spy is not None else "",
               "first_day": out["days"][0] if out["days"] else "", "last_day": out["days"][-1] if out["days"] else "",
               "days": len(out["days"]), "blocked": out["blocked"], "seconds": round(time.time() - t0, 1)}
    DATA.mkdir(parents=True, exist_ok=True)
    save(state, out, run_row)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    text = R.build(DATA, state, rules, rules_changed)
    REPORT.write_text(text, encoding="utf-8")
    print(f"처리한 날짜: {', '.join(out['days']) or '없음'}" + (f" · 멈춤: {out['blocked']}" if out["blocked"] else ""))
    print(f"실행 시간: {run_row['seconds']}초 (시세 받기 포함)")
    import os
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
