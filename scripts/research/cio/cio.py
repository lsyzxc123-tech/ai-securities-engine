"""CIO 자본 배분 — 시장 국면 판별 + 국면별 Thompson sampling (섀도 전용, 계산만, AI 호출 없음).

사전 등록: research/prereg/R-016-1.md (숫자는 그 문서 그대로). 실전 비중·도태와 무관 — 비중 기록만.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import engine_params as EP  # noqa: E402  (못 읽으면 실행을 멈춤)

COST, H, K = 0.20, 10, 5
KAPPA = 0.25
DRAWS = 4000
SEED = 20261124
VIX_LOW, VIX_HIGH = 15.0, 25.0
OFFICIAL_FROM = "2026-11-25"
MIN_PICKS = 50
MIN_DAYS = EP.param("research", "cio", "min_days")   # 판단 표본 기준: 비공개 firm/engine_params.yaml `research.cio` (사전 등록 원문 그대로)
BOOT, BLOCK = 2000, 5
MDD_MULT = 2.5
NA = "미확인"


# ───────────── 1. 국면 ─────────────
def regimes(spy: pd.Series, vix: pd.Series) -> pd.DataFrame:
    """날짜별 추세·VIX 구간·Thompson 칸. spy·vix = 종가 시리즈 (index = 날짜)."""
    s = spy.dropna().sort_index()
    ma50, ma200 = s.rolling(50).mean(), s.rolling(200).mean()
    out = pd.DataFrame({"spy": s, "ma50": ma50, "ma200": ma200})
    out["vix"] = vix.reindex(out.index).ffill(limit=3) if vix is not None and len(vix) else np.nan

    def trend(r):
        if pd.isna(r.ma200):
            return NA
        if r.spy > r.ma200 and r.ma50 > r.ma200:
            return "상승"
        if r.spy < r.ma200 and r.ma50 < r.ma200:
            return "하락"
        return "전환"

    out["trend"] = [trend(r) for r in out.itertuples()]
    out["vix_bucket"] = [NA if pd.isna(v) else ("낮음" if v < VIX_LOW else ("높음" if v > VIX_HIGH else "보통")) for v in out["vix"]]
    out["cell"] = [NA if t == NA or b == NA else f"{t}/{'VIX높음' if b == '높음' else 'VIX보통이하'}"
                   for t, b in zip(out["trend"], out["vix_bucket"])]
    out.index = pd.Index([str(pd.Timestamp(d).date()) for d in out.index], name="date")
    return out


# ───────────── 2. 성공 기록 ─────────────
def picks(scores: pd.DataFrame) -> pd.DataFrame:
    """애널리스트별 하루 상위 5개 추천 (진화 회의와 같은 선택). success = ex_10 − 비용 > 0."""
    d = scores.copy()
    d["date"] = d["date"].astype(str)
    d = d.sort_values("score", ascending=False).groupby(["date", "dept"]).head(K)
    d["known_on"] = [str((pd.Timestamp(x) + pd.offsets.BDay(H)).date()) for x in d["date"]]
    d["success"] = (d[f"ex_{H}"] - COST > 0).astype(float).where(d[f"ex_{H}"].notna())
    return d.sort_values(["date", "dept"]).reset_index(drop=True)


# ───────────── 3. Thompson sampling ─────────────
def posteriors(pk: pd.DataFrame, D: str, cell: str, cell_of: dict, active: list[str]) -> dict:
    known = pk[(pk["known_on"] <= D) & pk["success"].notna()]
    known = known.assign(cell=known["date"].map(lambda x: cell_of.get(x, NA)))
    out = {}
    for a in active:
        k = known[known["dept"] == a]
        if cell == NA:
            s, f = k["success"].sum(), (1 - k["success"]).sum()
            al, be = 1 + s, 1 + f
        else:
            inn, oth = k[k["cell"] == cell], k[k["cell"] != cell]
            al = 1 + inn["success"].sum() + KAPPA * oth["success"].sum()
            be = 1 + (1 - inn["success"]).sum() + KAPPA * (1 - oth["success"]).sum()
        out[a] = (float(al), float(be), int(len(k)))
    return out


def thompson(post: dict, D: str) -> dict:
    names = sorted(post)
    if not names:
        return {}
    rng = np.random.default_rng(SEED + int(D.replace("-", "")))
    draws = np.column_stack([rng.beta(post[a][0], post[a][1], DRAWS) for a in names])
    best = draws.argmax(1)
    return {a: float((best == i).mean()) for i, a in enumerate(names)}


def allocate(pk: pd.DataFrame, reg: pd.DataFrame, done: set[str], run_utc: str, need_regime: bool = True) -> pd.DataFrame:
    """처리 안 한 신호일마다 비중 기록 (덧붙이기용 줄).
    need_regime=True 면 국면 기록이 있는 날만 처리 (야후 일시 장애로 '미확인'이 영구 기록되는 것 방지)."""
    cell_of = reg["cell"].to_dict() if len(reg) else {}
    rows = []
    for D in sorted(set(pk["date"]) - done):
        if need_regime and D not in cell_of:
            continue
        active = sorted(pk[pk["date"] <= D]["dept"].unique())
        cell = cell_of.get(D, NA)
        post = posteriors(pk, D, cell, cell_of, active)
        w = thompson(post, D)
        r = reg.loc[D] if D in reg.index else None
        for a in active:
            rows.append({"date": D, "trend": r["trend"] if r is not None else NA, "vix": r["vix"] if r is not None else np.nan,
                         "vix_bucket": r["vix_bucket"] if r is not None else NA, "cell": cell, "analyst": a,
                         "alpha": post[a][0], "beta": post[a][1], "n_known": post[a][2], "weight": w[a],
                         "ew_weight": 1 / len(active), "run_utc": run_utc})
    return pd.DataFrame(rows)


# ───────────── 4. 가상 장부 ─────────────
def mdd(contrib: pd.Series) -> float:
    if contrib.empty:
        return math.nan
    eq = np.cumprod(np.r_[1.0, 1 + contrib.to_numpy(float) / 100])
    return float(((np.maximum.accumulate(eq) - eq) / np.maximum.accumulate(eq)).max() * 100)


def book(weights: pd.DataFrame, pk: pd.DataFrame) -> pd.DataFrame:
    """신호일별 하루 기여(%): CIO·같은 비중·SPY. 그날 추천 결과가 하나라도 미확정이면 그 날은 '대기'로 뺀다."""
    day = pk.groupby(["date", "dept"]).agg(net=(f"ret_{H}", lambda x: (x - COST).mean()),
                                           n=(f"ret_{H}", "size"), done=(f"ret_{H}", lambda x: x.notna().all()))
    spy = (pk[f"ret_{H}"] - pk[f"ex_{H}"]).groupby(pk["date"]).mean()
    rows = []
    for D, g in weights.groupby("date"):
        sub = day.loc[D] if D in day.index.get_level_values(0) else pd.DataFrame(columns=["net", "n", "done"])
        if len(sub) == 0 or not sub["done"].all():
            continue
        net = sub["net"].reindex(g["analyst"]).fillna(0.0).to_numpy()
        rows.append({"date": D, "cell": g["cell"].iloc[0], "picks": int(sub["n"].sum()),
                     "cio": float((g["weight"].to_numpy() * net).sum() / H),
                     "ew": float((g["ew_weight"].to_numpy() * net).sum() / H),
                     "spy": float(spy.get(D, np.nan) / H)})
    return pd.DataFrame(rows, columns=["date", "cell", "picks", "cio", "ew", "spy"])


def block_ci(x: np.ndarray, seed: int = SEED) -> tuple[float, float]:
    n = len(x)
    if n == 0:
        return math.nan, math.nan
    blk = min(BLOCK, n)
    nb = math.ceil(n / blk)
    rng = np.random.default_rng(seed)
    st = rng.integers(0, n - blk + 1, size=(BOOT, nb))
    idx = (st[:, :, None] + np.arange(blk)[None, None, :]).reshape(BOOT, -1)[:, :n]
    lo, hi = np.percentile(x[idx].mean(1), [2.5, 97.5])
    return float(lo), float(hi)


def evaluate(bk: pd.DataFrame, official: bool) -> dict:
    b = bk[bk["date"] >= OFFICIAL_FROM] if official else bk[bk["date"] < OFFICIAL_FROM]
    b = b.dropna(subset=["cio", "ew"]).sort_values("date")
    out = {"days": len(b), "picks": int(b["picks"].sum()) if len(b) else 0}
    for k in ("cio", "ew", "spy"):
        c = b[k].dropna()
        out[f"{k}_ret"] = float((np.prod(1 + c.to_numpy() / 100) - 1) * 100) if len(c) else math.nan
        out[f"{k}_mdd"] = mdd(c)
    out["diff_mean"] = float((b["cio"] - b["ew"]).mean()) if len(b) else math.nan
    if not official:
        out["verdict"] = "참고 (이미 본 자료)"
    elif out["days"] < MIN_DAYS or out["picks"] < MIN_PICKS:
        out["verdict"] = f"판단 보류 ({out['days']}/{MIN_DAYS}일, {out['picks']}/{MIN_PICKS}건)"
    else:
        out["ci_lo"], out["ci_hi"] = block_ci((b["cio"] - b["ew"]).to_numpy(float))
        ok_mdd = not (out["cio_mdd"] > out["spy_mdd"] * MDD_MULT)
        out["verdict"] = "기준 충족" if out["ci_lo"] > 0 and ok_mdd else "미충족"
    return out
