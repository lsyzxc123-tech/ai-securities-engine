"""[3]·[4] 과거 재현 채점 — docs/과거재현_평가기준.md 4~6절 그대로. 봉인된 판단 파일만 읽는다.

  python scripts/replay/run.py score       10일 성적(주 판정) + 5일 참고. 마지막 신호의 10일 성적이 확정 전이면 아무것도 안 씀
  python scripts/replay/run.py score-h20   20일 성적 참고 추가 (판정에 안 씀)
결과: replay/<ID>/scores.csv, summary.json, reports/과거재현_<ID>.md
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import engine_params as EP
import random_baseline as RB
import score as S
from replay import check
from replay.common import (CUTOFFS, MAX_INVALID_DAYS, OUT, REPORT, SNAP, STATE, now_utc, read_json, sha_file, tg,
                           write_json)

AGENT_OUT = OUT / "agents"
DESK_OUT = OUT / "candidates"
BLOCK, REPS, SEED = 10, 10_000, 0
LIVE_FEAT = Path("desk/features")
LIVE_AGENTS = Path("desk/agents")
LIVE_DESK = Path("desk/candidates")


def block_bootstrap(x: np.ndarray, block: int = BLOCK, reps: int = REPS, seed: int = SEED) -> tuple[float, float]:
    """원형 블록 부트스트랩 평균의 5%·95% 지점."""
    n = len(x)
    if n == 0:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(n / block))
    starts = rng.integers(0, n, size=(reps, nb))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(reps, -1)[:, :n] % n
    means = x[idx].mean(axis=1)
    return float(np.percentile(means, 5)), float(np.percentile(means, 95))


def verdict(n: int, pct_vs_random: float, lo: float, hi: float) -> str:
    if n < EP.param("replay_min_picks"):
        return "표본 부족"
    if pct_vs_random >= 95 and lo > 0:
        return "무작위보다 낫다는 근거 있음"
    if pct_vs_random <= 5 and hi < 0:
        return "무작위보다 못하다는 근거 있음"
    return "근거 부족"


def verify_seal(st: dict) -> None:
    for p, h in st["seal"].items():
        if sha_file(Path(p)) != h:
            raise RuntimeError(f"봉인된 판단 파일이 바뀜: {p}")


def load(dir_: Path, pat: str) -> pd.DataFrame:
    fs = sorted(dir_.glob(pat))
    if not fs:
        return pd.DataFrame(columns=["date", "dept", "ticker", "score"])
    df = pd.concat((pd.read_csv(f) for f in fs), ignore_index=True)
    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    df["ticker"] = df["ticker"].astype(str).str.upper().str.replace(".", "-", regex=False)
    return df


def pool_frame(days: list[str]) -> pd.DataFrame:
    rows = []
    for d in days:
        t = pd.read_csv(SNAP / f"{d}.csv", usecols=["ticker"])["ticker"].astype(str).str.upper()
        rows += [(pd.Timestamp(d), x) for x in t]
    return pd.DataFrame(rows, columns=["date", "ticker"]).assign(dept="pool", score=0.0)


def desk_daily_diff(picks: pd.DataFrame, pool_ex: pd.DataFrame, col: str) -> pd.Series:
    """날짜별 (데스크 평균 − 후보군 전체 평균). 채점된 추천이 1개 이상인 날만."""
    px = pool_ex.dropna(subset=[col])
    pm = px.groupby("date")[col].mean()
    m = picks.merge(px[["date", "ticker", col]], on=["date", "ticker"]).groupby("date")[col].mean()
    return (m - pm.reindex(m.index)).dropna().sort_index()


def main_eval(desk: pd.DataFrame, pool_ex: pd.DataFrame, h: int) -> dict:
    col = f"ex_{h}"
    cmp = RB.compare(desk[["date", "dept", "ticker"]], pool_ex, h)
    diff = desk_daily_diff(desk, pool_ex, col)
    lo, hi = block_bootstrap(diff.to_numpy())
    sc = desk.merge(pool_ex[["date", "ticker", col]], on=["date", "ticker"]).dropna(subset=[col])
    out = {"horizon": h, "n_picks": int(len(sc)), "n_days": int(len(diff)),
           "n_unscored": int(len(desk) - len(sc)),
           "ai_mean_ex": float(sc[col].mean()) if len(sc) else None,
           "win_vs_spy": float((sc[col] > 0).mean()) if len(sc) else None,
           "rand_mean_ex": cmp.get("rand_mean_ex"), "rand_p05": cmp.get("rand_p05"), "rand_p95": cmp.get("rand_p95"),
           "pct_vs_random": cmp.get("ai_pct_vs_random"),
           "daily_diff_mean": float(diff.mean()) if len(diff) else None, "boot_p05": lo, "boot_p95": hi}
    # 판정은 반올림 전 값으로 (RB.compare 의 %위는 소수 1자리 반올림이라 원값을 다시 계산)
    out["pct_vs_random_raw"] = raw_pct(desk, pool_ex, h)
    out["verdict"] = verdict(out["n_picks"], out["pct_vs_random_raw"], lo, hi)
    return out


def raw_pct(picks: pd.DataFrame, pool_ex: pd.DataFrame, h: int) -> float:
    col = f"ex_{h}"
    px = pool_ex.dropna(subset=[col])
    by_day = {d: g.set_index("ticker")[col] for d, g in px.groupby("date")}
    ai, days = [], []
    for d, g in picks.groupby("date"):
        if d not in by_day:
            continue
        got = by_day[d].reindex(g["ticker"]).dropna()
        if len(got):
            ai.extend(got.tolist())
            days.append((by_day[d].to_numpy(), len(got)))
    if not ai:
        return float("nan")
    rand = np.empty(RB.DRAWS)
    for s in range(RB.DRAWS):
        rng = np.random.default_rng(s)
        rand[s] = np.concatenate([rng.choice(v, size=min(k, len(v)), replace=False) for v, k in days]).mean()
    return float(np.mean(rand < np.mean(ai)) * 100)


def per_agent(agents: pd.DataFrame, pool_ex: pd.DataFrame, h: int) -> list[dict]:
    col = f"ex_{h}"
    px = pool_ex.dropna(subset=[col])
    out = []
    for dept, g in agents.groupby("dept"):
        sc = g.merge(px[["date", "ticker", col]], on=["date", "ticker"])
        cmp = RB.compare(g[["date", "dept", "ticker"]], pool_ex, h)
        # C: 고름 vs 안 고름 (그 애널리스트가 판단한 날만 = 그 날 파일이 유효한 날)
        diffs = []
        for d, gp in px.groupby("date"):
            if d not in set(g["date"]) and d not in VALID_DAYS:
                continue
            chosen = set(g.loc[g["date"] == d, "ticker"])
            a = gp[gp["ticker"].isin(chosen)][col]
            b = gp[~gp["ticker"].isin(chosen)][col]
            if len(a) and len(b):
                diffs.append((d, a.mean() - b.mean()))
        dser = pd.Series(dict(diffs)).sort_index() if diffs else pd.Series(dtype=float)
        lo, hi = block_bootstrap(dser.to_numpy())
        # E: 점수 순서 (스피어만, 추천 3개 이상)
        rhos = []
        for _, gd in sc.groupby("date"):
            if len(gd) >= 3 and gd["score"].nunique() > 1 and gd[col].nunique() > 1:
                rhos.append(gd["score"].rank().corr(gd[col].rank()))
        out.append({"dept": dept, "status": g["status"].iloc[0], "n_picks": int(len(sc)),
                    "mean_ex": float(sc[col].mean()) if len(sc) else None,
                    "win_vs_spy": float((sc[col] > 0).mean()) if len(sc) else None,
                    "pct_vs_random": cmp.get("ai_pct_vs_random"),
                    "pick_minus_nonpick": float(dser.mean()) if len(dser) else None,
                    "pnp_boot_p05": lo, "pnp_boot_p95": hi,
                    "score_rank_corr": float(np.mean(rhos)) if rhos else None, "n_rank_days": len(rhos)})
    return out


VALID_DAYS: set = set()


def by_count(agents: pd.DataFrame, pool_ex: pd.DataFrame, h: int) -> list[dict]:
    """D: 정규 애널리스트 중 몇 명이 골랐나 (0~3) 별 평균."""
    col = f"ex_{h}"
    px = pool_ex[pool_ex["date"].isin(VALID_DAYS)].dropna(subset=[col])
    inc = agents[agents["status"] == "incumbent"].groupby(["date", "ticker"]).size().rename("k").reset_index()
    m = px.merge(inc, on=["date", "ticker"], how="left").fillna({"k": 0})
    return [{"k": int(k), "n": int(len(g)), "mean_ex": float(g[col].mean())} for k, g in m.groupby("k")]


def dropped(agents: pd.DataFrame, desk: pd.DataFrame, pool_ex: pd.DataFrame, h: int) -> dict:
    """F: 정규 추천 중 데스크 상위에 못 든 것."""
    col = f"ex_{h}"
    inc = agents[agents["status"] == "incumbent"][["date", "ticker"]].drop_duplicates()
    key = set(zip(desk["date"], desk["ticker"]))
    dr = inc[[(d, t) not in key for d, t in zip(inc["date"], inc["ticker"])]]
    sc = dr.merge(pool_ex[["date", "ticker", col]], on=["date", "ticker"]).dropna(subset=[col])
    return {"n": int(len(sc)), "mean_ex": float(sc[col].mean()) if len(sc) else None}


def book_mdd(desk: pd.DataFrame, opens: pd.DataFrame, closes: pd.DataFrame, h: int) -> dict:
    """가상 장부: 매일 자본 1/10을 그날 데스크 추천에 똑같이, 다음 날 시가 매수 → h거래일째 종가 매도."""
    idx = closes.index
    cohorts = []
    for d, g in desk.groupby("date"):
        pos = idx.searchsorted(d, side="right")
        if pos + h - 1 >= len(idx):
            continue
        tk = [t for t in g["ticker"] if t in closes.columns and pd.notna(opens[t].iloc[pos])
              and pd.notna(closes[t].iloc[pos + h - 1]) and opens[t].iloc[pos] > 0]
        if tk:
            cohorts.append((pos, pos + h - 1, tk))
    if not cohorts:
        return {}
    first, last = cohorts[0][0], max(c[1] for c in cohorts)
    cash, held, eq = 1.0, [], []
    prev_eq = 1.0
    starts = {}
    for c in cohorts:
        starts.setdefault(c[0], []).append(c)
    for i in range(first, last + 1):
        for _, end, tk in starts.get(i, []):
            alloc = min(cash, prev_eq * 0.1)
            if alloc > 0:
                sh = {t: alloc / len(tk) / opens[t].iloc[i] for t in tk}
                cash -= alloc
                held.append((end, sh))
        val = sum(sum(n * (closes[t].iloc[i] if pd.notna(closes[t].iloc[i]) else 0.0) for t, n in sh.items())
                  for _, sh in held)
        e = cash + val
        eq.append(e)
        prev_eq = e
        for end, sh in [x for x in held if x[0] == i]:
            cash += sum(n * closes[t].iloc[i] for t, n in sh.items())
        held = [x for x in held if x[0] != i]
    eqs = pd.Series(eq, index=idx[first:last + 1])
    spy = closes[S.BENCH].iloc[first:last + 1]

    def mdd(s):
        return float((s / s.cummax() - 1).min() * 100)
    return {"from": str(eqs.index[0].date()), "to": str(eqs.index[-1].date()),
            "book_ret": float((eqs.iloc[-1] - 1) * 100), "book_mdd": mdd(eqs),
            "spy_ret": float((spy.iloc[-1] / spy.iloc[0] - 1) * 100), "spy_mdd": mdd(spy)}


def concordance(days: list[str], agents: pd.DataFrame, desk: pd.DataFrame) -> list[dict]:
    """재현 일치도 (기록만): 실전 특징표·추천이 남아 있는 날만."""
    out = []
    for d in days:
        lf = LIVE_FEAT / f"{d}.csv"
        if not lf.exists():
            continue
        live, rep = pd.read_csv(lf).set_index("ticker"), pd.read_csv(SNAP / f"{d}.csv").set_index("ticker")
        common = live.index.intersection(rep.index)
        cols = {}
        for c in live.columns:
            if c in rep.columns and pd.api.types.is_numeric_dtype(live[c]) and pd.api.types.is_numeric_dtype(rep[c]):
                a, b = live.loc[common, c], rep.loc[common, c]
                both = a.notna() & b.notna()
                cols[c] = {"mean_abs_diff": round(float((a[both] - b[both]).abs().mean()), 3) if both.any() else None,
                           "live_na": int(a.isna().sum()), "replay_na": int(b.isna().sum())}
        row = {"date": d, "n_common": int(len(common)), "columns": cols}
        ts = pd.Timestamp(d)
        la, ld = LIVE_AGENTS / f"{d}.csv", LIVE_DESK / f"{d}-analyst-desk.csv"
        if la.exists() and la.stat().st_size:
            l = pd.read_csv(la)
            r = agents[agents["date"] == ts]
            row["agent_overlap"] = {dept: {"live": int((l["dept"] == dept).sum()),
                                           "replay": int((r["dept"] == dept).sum()),
                                           "same": len(set(l.loc[l["dept"] == dept, "ticker"])
                                                       & set(r.loc[r["dept"] == dept, "ticker"]))}
                                    for dept in sorted(set(l["dept"]) | set(r["dept"]))}
        if ld.exists() and ld.stat().st_size:
            l = set(pd.read_csv(ld)["ticker"])
            r = set(desk.loc[desk["date"] == ts, "ticker"])
            row["desk_overlap"] = {"live": len(l), "replay": len(r), "same": len(l & r)}
        out.append(row)
    return out


def f(x, d=2, pct=False):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "–"
    return f"{x:+.{d}f}%p" if pct else f"{x:.{d}f}"


def report(sm: dict) -> str:
    m, st = sm["main_10"], sm
    L = [f"# 과거 재현 보고서 — 애널리스트 데스크 {sm['window']} (재현 성적, 실시간 섀도와 별도)", "",
         f"- 작성 {sm['scored_at']} · 기준 `docs/과거재현_평가기준.md` (커밋 {sm['criteria_commit'][:8]}) · 모델 {sm['model']}",
         f"- 유효 {sm['valid_days']}일 / 무효 {sm['invalid_days']}일 · 판단 비용 ${sm['cost_usd']:.3f}", "",
         "## 결론 (주 판정: 데스크 상위 추천, 10일 초과수익)", "",
         f"**{m['verdict']}**", "",
         "| 항목 | 값 |", "|---|---|",
         f"| 채점된 추천 / 날짜 | {m['n_picks']}건 / {m['n_days']}일 (가격 없어 제외 {m['n_unscored']}건) |",
         f"| 데스크 평균 초과수익 (SPY 대비) | {f(m['ai_mean_ex'], pct=True)} |",
         f"| SPY 이긴 비율 | {f(m['win_vs_spy'] * 100 if m['win_vs_spy'] is not None else None, 1)}% |",
         f"| 무작위 1,000번 평균 (5%~95%) | {f(m['rand_mean_ex'], pct=True)} ({f(m['rand_p05'], pct=True)} ~ {f(m['rand_p95'], pct=True)}) |",
         f"| 무작위 대비 %위 | {f(m['pct_vs_random_raw'], 1)} (기준: 95 이상이면 '낫다', 5 이하면 '못하다') |",
         f"| 날짜별 차이 평균 (블록 부트스트랩 5%~95%) | {f(m['daily_diff_mean'], pct=True)} ({f(m['boot_p05'], pct=True)} ~ {f(m['boot_p95'], pct=True)}) |",
         "", "판정은 아무것도 자동으로 바꾸지 않음 (가중치·승격·주문 반영은 따로 승인).", "",
         "## 참고 (기록만, 판정에 안 씀)", ""]
    for k in ("main_5", "main_20"):
        if k in sm:
            r = sm[k]
            L.append(f"- {r['horizon']}일: 평균 {f(r['ai_mean_ex'], pct=True)}, 무작위 대비 {f(r['pct_vs_random_raw'], 1)}%위, "
                     f"부트스트랩 {f(r['boot_p05'], pct=True)} ~ {f(r['boot_p95'], pct=True)}")
    x = sm.get("excl_first5")
    if x:
        L.append(f"- 7월 첫 5거래일 제외 (학습 마감 경계 점검): 평균 {f(x['ai_mean_ex'], pct=True)}, 무작위 대비 "
                 f"{f(x['pct_vs_random_raw'], 1)}%위, 부트스트랩 {f(x['boot_p05'], pct=True)} ~ {f(x['boot_p95'], pct=True)} → {x['verdict']}")
    b = sm.get("book", {})
    if b:
        L.append(f"- 가상 장부 ({b['from']}~{b['to']}): 수익 {b['book_ret']:+.2f}% · MDD {b['book_mdd']:.2f}% / "
                 f"SPY 수익 {b['spy_ret']:+.2f}% · MDD {b['spy_mdd']:.2f}%")
    L += ["", "### 애널리스트별 (10일)", "",
          "| 애널리스트 | 상태 | 추천 | 평균 초과 | SPY 승률 | 무작위 %위 | 고름−안 고름 (5%~95%) | 점수 순서 상관 |",
          "|---|---|---|---|---|---|---|---|"]
    for a in sm["agents_10"]:
        L.append(f"| {a['dept']} | {a['status']} | {a['n_picks']} | {f(a['mean_ex'], pct=True)} | "
                 f"{f(a['win_vs_spy'] * 100 if a['win_vs_spy'] is not None else None, 1)}% | {f(a['pct_vs_random'], 1)} | "
                 f"{f(a['pick_minus_nonpick'], pct=True)} ({f(a['pnp_boot_p05'], pct=True)} ~ {f(a['pnp_boot_p95'], pct=True)}) | "
                 f"{f(a['score_rank_corr'])} ({a['n_rank_days']}일) |")
    L += ["", "### 정규 3명 중 고른 사람 수별 (10일, 그날 본 전 종목)", "", "| 고른 수 | 종목·일 | 평균 초과 |", "|---|---|---|"]
    for r in sm["by_count_10"]:
        L.append(f"| {r['k']} | {r['n']} | {f(r['mean_ex'], pct=True)} |")
    dr = sm["dropped_10"]
    L += ["", f"- 데스크에서 빠진 정규 추천: {dr['n']}건, 평균 {f(dr['mean_ex'], pct=True)} (데스크 {f(m['ai_mean_ex'], pct=True)})"]
    if sm["concordance"]:
        L += ["", "### 재현 일치도 (실전 기록이 있는 날)", ""]
        for c in sm["concordance"]:
            price = {k: v["mean_abs_diff"] for k, v in c["columns"].items() if k in ("close", "ret_20", "rsi14", "rvol")}
            L.append(f"- {c['date']}: 공통 종목 {c['n_common']}, 가격 항목 평균 차이 {price}, "
                     f"데스크 겹침 {c.get('desk_overlap', '실전 기록 없음')}")
    if sm["invalid_list"]:
        L += ["", "### 무효일", ""] + [f"- {d}: {'; '.join(v)}" for d, v in sm["invalid_list"].items()]
    bl = SNAP / "_blanks.csv"
    if bl.exists():
        b = pd.read_csv(bl)
        cols = [c for c in b.columns if c not in ("ticker", "days")]
        nz = b[b[cols].sum(axis=1) > 0]
        L += ["", f"### 재무 빈칸 (종목별, {int(b['days'].iloc[0])}일 중 빈칸 날 수 — 빈칸은 채우지 않음)", ""]
        for r in nz.itertuples(index=False):
            items = [f"{c} {getattr(r, c)}" for c in cols if getattr(r, c) > 0]
            L.append(f"- {r.ticker}: " + ", ".join(items))
        if nz.empty:
            L.append("- 없음")
    L += ["", "### 한계 (설계안 9절)", "",
          "- 뉴스 출처가 실전(Yahoo)과 다름 (Alpaca 과거 뉴스)",
          "- 선행 PER(fwd_pe) 전부 빈칸 (과거 값 없음)",
          "- 종목 목록은 11월 기준 40종목, 애널리스트 지침은 11월 작성",
          "- 매출총이익률(gross_margin)·EPS 성장률(eps_yoy)은 SEC 공시 항목과 Yahoo 항목의 정의가 달라 실전과 값이 다를 수 있음"
          " (1차 dryrun 11-03·11-04 평균 차이: 매출총이익률 5~7.5%p, EPS 성장률 약 10%p)",
          "- rvol(상대 거래량)은 실전이 장 마감 직후 거래량, 재현이 확정 거래량이라 소폭 다를 수 있음"]
    return "\n".join(L) + "\n"


def main(h20: bool = False) -> None:
    global VALID_DAYS
    args = argparse.Namespace(h20=h20)
    st = read_json(STATE, None)
    if not st or "finalized_at" not in st:
        raise RuntimeError("판단 단계가 끝나지 않음 — 채점 불가")
    verify_seal(st)
    agents = load(AGENT_OUT, "*.csv")
    desk = load(DESK_OUT, "*-analyst-desk.csv")
    VALID_DAYS = set(pd.to_datetime([d for d in st["days"] if d not in st["invalid_days"]]))
    pool = pool_frame(st["days"])
    pool = pool[pool["date"].isin(VALID_DAYS)]
    tickers = sorted(set(pool["ticker"]) | {S.BENCH})
    opens, closes = S.download(tickers, pool["date"].min() - pd.Timedelta(days=5))
    opens.index, closes.index = (pd.to_datetime(x.index).tz_localize(None).normalize() for x in (opens, closes))
    h_need = 20 if args.h20 else 10
    last = max(VALID_DAYS)
    pos = closes.index.searchsorted(last, side="right")
    if pos + h_need - 1 >= len(closes.index):
        print(f"마지막 신호 {last.date()} 의 {h_need}일 성적이 아직 확정 전 — 채점하지 않음")
        return
    pool_ex = S.score(pool, opens, closes)
    pool_ex["date"] = pd.to_datetime(pool_ex["date"])
    prev = read_json(OUT / "summary.json", {})
    if not args.h20 and prev.get("main_10"):
        print("10일 채점은 이미 끝남 (1회만) — 다시 계산하지 않음")
        return
    if args.h20 and not prev.get("main_10"):
        raise RuntimeError("10일 채점이 먼저")
    if args.h20:
        sm = prev
        sm["main_20"] = main_eval(desk, pool_ex, 20)
        sm["h20_scored_at"] = now_utc()
    else:
        reg_entry = [u for u in read_json(check.REGISTRY, {"used": []})["used"] if u["id"] == OUT.name][0]
        first5 = sorted(VALID_DAYS)[:5]
        sm = {"window": OUT.name, "scored_at": now_utc(), "criteria_commit": reg_entry["criteria_doc"]["commit"],
              "model": st["model"], "cutoffs_sha256": sha_file(CUTOFFS),
              "valid_days": len(VALID_DAYS), "invalid_days": len(st["invalid_days"]),
              "replay_invalid": len(st["invalid_days"]) > MAX_INVALID_DAYS,
              "invalid_list": st["invalid_days"], "cost_usd": st.get("cost_usd", 0.0),
              "main_10": main_eval(desk, pool_ex, 10), "main_5": main_eval(desk, pool_ex, 5),
              "excl_first5": main_eval(desk[~desk["date"].isin(first5)], pool_ex, 10),
              "agents_10": per_agent(agents, pool_ex, 10), "by_count_10": by_count(agents, pool_ex, 10),
              "dropped_10": dropped(agents, desk, pool_ex, 10), "book": book_mdd(desk, opens, closes, 10),
              "concordance": concordance(st["days"], agents, desk)}
        if sm["replay_invalid"]:
            sm["main_10"]["verdict"] = "재현 전체 무효 (무효일 허용치 초과)"
        check.set_status("scored")
    pool_ex.to_csv(OUT / "scores.csv", index=False)
    write_json(OUT / "summary.json", sm)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(report(sm), encoding="utf-8")
    m = sm["main_10"]
    msg = (f"🧪 <b>과거 재현 채점{' (20일 참고 추가)' if args.h20 else ''}</b> ({OUT.name})\n"
           f"- 판정: <b>{m['verdict']}</b>\n"
           f"- 데스크 10일 평균 초과 {f(m['ai_mean_ex'], pct=True)}, 무작위 대비 {f(m['pct_vs_random_raw'], 1)}%위\n"
           f"- 부트스트랩 5~95%: {f(m['boot_p05'], pct=True)} ~ {f(m['boot_p95'], pct=True)}\n"
           f"- 보고서: {REPORT}")
    print(msg)
    tg(msg)

