"""무작위 선정 비교 (기록만) — AI가 고른 종목이 같은 후보군에서 무작위로 고른 것보다 나은지.

기준: docs/research_backlog.md "애널리스트 데스크 평가 기준" (2026-11-06 고정)
  - 대상: 애널리스트별 추천(desk/agents/*.csv) + 데스크 합의 추천(desk/candidates/*-analyst-desk.csv)
  - 후보군: 그날 특징표(desk/features/<날짜>.csv)에 있던 종목
  - 같은 날·같은 후보군·같은 개수를 무작위로 뽑기를 1,000번(씨앗 0~999 고정) 반복
  - 수익: scripts/score.py 와 같은 방식 (다음 거래일 시가 진입, h거래일째 종가, SPY 대비 초과수익 %p)
  - 추천 60건 미만이면 '표본 부족'. 합격선은 없음 — 기록만 한다
결과: ledger/random_baseline.csv  (판정·주문·가중치에 쓰지 않음)
"""
from pathlib import Path

import numpy as np
import pandas as pd

import engine_params as EP
import score as S

AGENT_DIR = Path("desk/agents")
DESK_DIR = Path("desk/candidates")
FEAT_DIR = Path("desk/features")
OUT = Path("ledger/random_baseline.csv")
HORIZONS = [5, 10, 20]
DRAWS = 1000


def read_dir(files: list[Path]) -> pd.DataFrame:
    files = [f for f in files if f.stat().st_size > 0]
    df = pd.concat((pd.read_csv(f) for f in files), ignore_index=True) if files else pd.DataFrame()
    if df.empty:
        return pd.DataFrame(columns=["date", "dept", "ticker"])
    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    df["ticker"] = df["ticker"].astype(str).str.upper().str.replace(".", "-", regex=False)
    return df.drop_duplicates(["date", "dept", "ticker"])[["date", "dept", "ticker"]]


def pools() -> dict[pd.Timestamp, list[str]]:
    out = {}
    for f in sorted(FEAT_DIR.glob("????-??-??.csv")):
        t = pd.read_csv(f, usecols=["ticker"])["ticker"].astype(str).str.upper().str.replace(".", "-", regex=False)
        out[pd.Timestamp(f.stem)] = sorted(set(t))
    return out


def compare(picks: pd.DataFrame, pool_ex: pd.DataFrame, h: int) -> dict:
    """picks: 한 그룹의 (date, ticker). pool_ex: 후보군 전체의 (date, ticker, ex_h)."""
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
    n = len(ai)
    row = {"horizon": h, "n_picks": n}
    if n == 0:
        return {**row, "status": "채점된 추천 없음"}
    rand = np.empty(DRAWS)
    for s in range(DRAWS):
        rng = np.random.default_rng(s)
        vals = [rng.choice(v, size=min(k, len(v)), replace=False) for v, k in days]
        rand[s] = np.concatenate(vals).mean()
    m = float(np.mean(ai))
    return {**row,
            "ai_mean_ex": round(m, 3),
            "ai_win_vs_spy": round(float(np.mean(np.array(ai) > 0)), 3),
            "rand_mean_ex": round(float(rand.mean()), 3),
            "rand_p05": round(float(np.percentile(rand, 5)), 3),
            "rand_p95": round(float(np.percentile(rand, 95)), 3),
            "ai_pct_vs_random": round(float(np.mean(rand < m)) * 100, 1),
            "status": "기록" if n >= EP.param("random_baseline_min_picks") else "표본 부족"}


def main() -> None:
    pool = pools()
    agents = read_dir(sorted(AGENT_DIR.glob("*.csv")))
    desk = read_dir(sorted(DESK_DIR.glob("*-analyst-desk.csv")))
    picks = pd.concat([agents, desk], ignore_index=True)
    if picks.empty or not pool:
        print("무작위 비교: 추천 또는 특징표 없음 — 건너뜀")
        return
    universe = pd.DataFrame([(d, t) for d, ts in pool.items() for t in ts], columns=["date", "ticker"])
    universe = universe[universe["date"].isin(set(picks["date"]))]
    if universe.empty:
        print("무작위 비교: 추천 날짜의 특징표 없음 — 건너뜀")
        return
    universe = universe.assign(dept="pool", score=0.0)
    tickers = sorted(set(universe["ticker"]) | {S.BENCH})
    opens, closes = S.download(tickers, universe["date"].min() - pd.Timedelta(days=5))
    pool_ex = S.score(universe, opens, closes)
    pool_ex["date"] = pd.to_datetime(pool_ex["date"])
    rows = []
    for grp, g in picks.groupby("dept"):
        for h in HORIZONS:
            rows.append({"group": grp, **compare(g, pool_ex, h)})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(OUT, index=False)
    print(f"무작위 비교 기록 → {OUT} ({len(rows)}줄, 기록만 — 판정에 쓰지 않음)")


if __name__ == "__main__":
    main()
