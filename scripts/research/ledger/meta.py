"""메타라벨 모델 — L2 로지스틱 회귀(numpy 직접 구현) + Purged K-fold + 섀도 장부 (AI·외부 API·새 라이브러리 없음).

사전 등록: research/prereg/R-015-1.md 2~5절. 숫자는 그 문서 그대로다 (바꾸려면 새 사전 등록).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import engine_params as EP  # noqa: E402  (못 읽으면 실행을 멈춤)

FEATURES = ["f_ret_5", "f_ret_20", "f_ret_60", "f_rs_20", "f_rsi14", "f_dist_ma50", "f_dist_ma200", "f_off_52w_high",
            "f_rvol", "f_atr_pct", "n_depts", "analyst_max", "tm_p_target", "tm_p_stop", "tm_ev_R"]
LAM = 1.0
MIN_TRAIN, MIN_POS = 100, 20
K, EMBARGO = 5, 10
OFFICIAL_FROM = "2026-11-25"
MIN_N = 50
MIN_DAYS = EP.param("research", "ledger_meta", "min_days")   # 판단 표본 기준: 비공개 firm/engine_params.yaml `research.ledger_meta` (사전 등록 원문 그대로)
BOOT, BLOCK, SEED = 2000, 5, 20261124


# ───────────── 모델 ─────────────
class Logit:
    """L2 로지스틱 회귀 (뉴턴법). 결측은 학습 중앙값, 표준화는 학습 평균·표준편차."""

    def fit(self, X: pd.DataFrame, y: np.ndarray, lam: float = LAM) -> "Logit":
        X = X.astype(float)
        self.med = X.median().fillna(0.0)
        Z = X.fillna(self.med)
        self.mu, self.sd = Z.mean(), Z.std(ddof=0).replace(0, 1.0).fillna(1.0)
        A = np.c_[np.ones(len(Z)), ((Z - self.mu) / self.sd).to_numpy()]
        w = np.zeros(A.shape[1])
        P = np.eye(A.shape[1]) * lam
        P[0, 0] = 0.0                         # 절편은 벌점 없음
        for _ in range(50):
            p = 1 / (1 + np.exp(-np.clip(A @ w, -30, 30)))
            g = A.T @ (p - y) + P @ w
            H = (A * (p * (1 - p))[:, None]).T @ A + P
            step = np.linalg.solve(H + 1e-9 * np.eye(len(w)), g)
            w -= step
            if np.abs(step).max() < 1e-8:
                break
        self.w = w
        self.base = float(np.mean(y))
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        Z = X.astype(float).fillna(self.med)
        A = np.c_[np.ones(len(Z)), ((Z - self.mu) / self.sd).to_numpy()]
        return 1 / (1 + np.exp(-np.clip(A @ self.w, -30, 30)))


def labeled(df: pd.DataFrame) -> pd.DataFrame:
    d = df[df["out_final"].astype(bool) & df["out_R"].notna()].copy()
    d["y"] = (d["out_R"] > 0).astype(float)
    d["exit"] = d["out_exit_date"].fillna(d["signal_date"]).astype(str)
    return d


def can_train(d: pd.DataFrame) -> bool:
    return len(d) >= MIN_TRAIN and d["y"].sum() >= MIN_POS


# ───────────── 평가 지표 ─────────────
def auc(y: np.ndarray, p: np.ndarray) -> float:
    pos, neg = p[y == 1], p[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return math.nan
    r = pd.Series(np.r_[pos, neg]).rank().to_numpy()
    return float((r[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def brier(y: np.ndarray, p: np.ndarray) -> float:
    return float(np.mean((p - y) ** 2))


# ───────────── Purged K-fold ─────────────
def purged_folds(d: pd.DataFrame, k: int = K, embargo: int = EMBARGO) -> list[tuple[np.ndarray, np.ndarray]]:
    """신호일 순서 k 묶음. 시험 [첫 신호일, 마지막 청산일] 과 겹치는 학습 줄 제거 + 시험 뒤 embargo 영업일 제거."""
    days = sorted(d["signal_date"].unique())
    chunks = [c for c in np.array_split(np.array(days), k) if len(c)]
    out = []
    for c in chunks:
        te = d["signal_date"].isin(c).to_numpy()
        t0, t1 = str(c[0]), str(d.loc[te, "exit"].max())
        emb_end = str(np.busday_offset(str(c[-1]), embargo, roll="forward"))
        overlap = (d["signal_date"] <= t1) & (d["exit"] >= t0)
        after = (d["signal_date"] > str(c[-1])) & (d["signal_date"] <= emb_end)
        tr = (~te) & ~overlap.to_numpy() & ~after.to_numpy()
        out.append((np.where(tr)[0], np.where(te)[0]))
    return out


def cv(df: pd.DataFrame) -> dict:
    d = labeled(df).sort_values("signal_date").reset_index(drop=True)
    res = {"n": len(d), "pos": int(d["y"].sum()) if len(d) else 0, "folds": 0, "auc": math.nan, "brier": math.nan,
           "brier_base": math.nan, "skill": math.nan, "note": ""}
    if not can_train(d):
        res["note"] = f"학습 표본 부족 ({len(d)}/{MIN_TRAIN}건, 성공 {res['pos']}/{MIN_POS})"
        return res
    p = np.full(len(d), np.nan)
    pb = np.full(len(d), np.nan)
    used = 0
    for tr, te in purged_folds(d):
        t = d.iloc[tr]
        if not can_train(t):
            continue
        m = Logit().fit(t[FEATURES], t["y"].to_numpy())
        p[te] = m.predict(d.iloc[te][FEATURES])
        pb[te] = m.base
        used += 1
    ok = ~np.isnan(p)
    res["folds"] = used
    if ok.sum() == 0:
        res["note"] = "fold 마다 학습 표본 부족 (purge 뒤)"
        return res
    y = d["y"].to_numpy()[ok]
    res.update(oos_n=int(ok.sum()), auc=auc(y, p[ok]), brier=brier(y, p[ok]), brier_base=brier(y, pb[ok]))
    res["skill"] = 1 - res["brier"] / res["brier_base"] if res["brier_base"] > 0 else math.nan
    return res


# ───────────── 섀도 장부 (덧붙이기만) ─────────────
SHADOW_COLS = ["signal_date", "id", "ticker", "decision", "p", "base", "meta_take", "train_n", "train_pos", "note", "run_utc"]


def shadow(df: pd.DataFrame, done_ids: set[str], run_utc: str) -> pd.DataFrame:
    """처리 안 한 후보만: 신호일 D 의 후보는 청산일 < D 인 확정 결과로 학습 → p 기록, 채택 후보는 메타 채택/거절.
    한 번 기록한 후보(id)는 다시 계산하지 않는다. 늦게 들어온 후보도 그날 기준 정보로만 예측한다."""
    lab = labeled(df)
    todo = df[~df["id"].isin(done_ids)]
    rows = []
    for D in sorted(set(todo["signal_date"])):
        t = lab[lab["exit"] < D]
        day = todo[todo["signal_date"] == D]
        if not can_train(t):
            for r in day.itertuples():
                rows.append({"signal_date": D, "id": r.id, "ticker": r.ticker, "decision": r.decision, "p": np.nan,
                             "base": np.nan, "meta_take": np.nan, "train_n": len(t), "train_pos": int(t["y"].sum()),
                             "note": "학습 표본 부족", "run_utc": run_utc})
            continue
        m = Logit().fit(t[FEATURES], t["y"].to_numpy())
        p = m.predict(day[FEATURES])
        for r, pi in zip(day.itertuples(), p):
            take = (pi >= m.base) if r.decision == "채택" else np.nan
            rows.append({"signal_date": D, "id": r.id, "ticker": r.ticker, "decision": r.decision, "p": float(pi),
                         "base": m.base, "meta_take": take, "train_n": len(t), "train_pos": int(t["y"].sum()),
                         "note": "", "run_utc": run_utc})
    return pd.DataFrame(rows, columns=SHADOW_COLS)


def block_ci(day_vals: pd.Series, seed: int = SEED) -> tuple[float, float]:
    """신호일 단위 값(그날 메타 채택 평균 R − 채택 전체 평균 R)의 연속 5일 블록 다시 뽑기 95% 구간."""
    x = day_vals.dropna().to_numpy(float)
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


def compare(sh: pd.DataFrame, df: pd.DataFrame, official: bool, skill: float) -> dict:
    """섀도 비교 (5절). official=True 면 신호일 ≥ 2026-11-25 만."""
    s = sh[(sh["decision"] == "채택") & sh["p"].notna()].merge(
        df[["id", "out_final", "out_R"]], on="id", how="left")
    s = s[s["out_final"].astype(bool) & s["out_R"].notna()]
    s = s[s["signal_date"] >= OFFICIAL_FROM] if official else s[s["signal_date"] < OFFICIAL_FROM]
    out = {"n": len(s), "days": int(s["signal_date"].nunique()), "taken": int(s["meta_take"].astype(bool).sum()),
           "all_R": float(s["out_R"].mean()) if len(s) else math.nan,
           "take_R": float(s.loc[s["meta_take"].astype(bool), "out_R"].mean()) if s["meta_take"].astype(bool).any() else math.nan}
    out["diff"] = out["take_R"] - out["all_R"] if len(s) else math.nan
    if not official:
        out["verdict"] = "참고 (이미 본 자료)"
        return out
    if out["n"] < MIN_N or out["days"] < MIN_DAYS:
        out["verdict"] = f"판단 보류 ({out['n']}/{MIN_N}건, {out['days']}/{MIN_DAYS}일)"
        return out
    per = s.groupby("signal_date").apply(
        lambda g: (g.loc[g["meta_take"].astype(bool), "out_R"].mean() if g["meta_take"].astype(bool).any() else 0.0)
        - g["out_R"].mean(), include_groups=False)
    out["ci_lo"], out["ci_hi"] = block_ci(per)
    out["verdict"] = "기준 충족" if out["ci_lo"] > 0 and skill > 0 else "미충족"
    return out
