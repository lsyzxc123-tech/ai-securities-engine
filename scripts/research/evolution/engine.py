"""애널리스트 진화 엔진 — 연구용 1판 (읽기 전용, AI 호출 없음, 비용 $0).

기준: docs/research/진화엔진_기준.md (2026-11-24, 결과 보기 전 고정). 숫자·문턱은 모두 그 문서 그대로다.
읽는 것: desk/agents, desk/features, ledger/agent_scores.csv, ledger/scores.csv, ledger/gate_log.csv, ledger/api_usage.csv
쓰는 것: 없음 (쓰기는 run.py 가 data/research/evolution/·docs/research/ 에만 한다)
agents/registry.json·firm/·ledger/·desk/·scripts/evolve.py 는 읽기만 한다.
"""
from __future__ import annotations

import math
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import engine_params as EP  # noqa: E402


def stop_atr() -> float:
    """1R = 손절 ATR 배수 × ATR. 값은 비공개 firm/gate_rules.yaml (못 읽으면 실행을 멈춤)."""
    return float(EP.rule("risk", "stop_atr"))


# ── 기준 문서 2~4절 (바꾸려면 새 보완 문서 + 사용자 승인) ──
CUTOFF = "2026-07-01"          # 애널리스트 모델 학습 마감 다음 달 1일 (firm/model_cutoffs.yaml)
H = 10                         # 주 보유 기간 (거래일)
COST = 0.20                    # 왕복 비용 %p (slippage_bps 10 × 2)
N_ALL, M_ALL = 60, 20          # 애널리스트 전체 최소 추천 수·신호일 수
N_REG, M_REG = 30, 10          # 국면 하나
N_CELL, M_CELL = 20, 8         # 분열 칸
BOOT, BLOCK, SEED = 2000, 5, 20261124
WATCH_P = 0.25                 # 참고 Brier 에서 관망의 p
MDD_MULT = 2.5
PARENT_MIN_N = 20              # 변이 부모 자격
OVERFIT_MIN_N, OVERFIT_GAP_R = 20, 0.5
COST_SHARE = 0.20              # 변이 섀도 추가 호출 ≤ 기존 애널리스트 호출의 20%
BOOK_START, BOOK_SLOT = 100_000.0, 0.10
WEIGHTED_TOP = 5
REG_UP, REG_DOWN, REG_NA = "위", "아래", "미확인"
LABELS = ("도태 후보", "국면 약점", "유지", "상위 확실", "판단 보류")


# ───────────────────────── 자료 읽기 ─────────────────────────
def _csvs(folder: Path, pattern: str) -> list[Path]:
    return sorted(p for p in folder.glob(pattern) if p.stat().st_size > 0)


def load(root: Path = ROOT) -> dict:
    agents = [pd.read_csv(p) for p in _csvs(root / "desk/agents", "*.csv")]
    agents = pd.concat(agents, ignore_index=True) if agents else pd.DataFrame(columns=["date", "dept", "ticker", "score"])
    feats = {}
    for p in _csvs(root / "desk/features", "????-??-??.csv"):
        f = pd.read_csv(p)
        feats[p.stem] = f[[c for c in ("ticker", "atr_pct", "sector") if c in f.columns]]
    scores = [pd.read_csv(root / f) for f in ("ledger/agent_scores.csv", "ledger/scores.csv") if (root / f).exists()]
    scores = pd.concat(scores, ignore_index=True) if scores else pd.DataFrame(columns=["date", "dept", "ticker"])
    gl = root / "ledger/gate_log.csv"
    gate = pd.read_csv(gl) if gl.exists() else pd.DataFrame(columns=["signal_date", "risk_scale"])
    usage = root / "ledger/api_usage.csv"
    missing = root / "ledger/analyst_missing.csv"
    return {"agents": agents, "feats": feats, "scores": scores, "gate": gate,
            "usage": pd.read_csv(usage) if usage.exists() else pd.DataFrame(columns=["timestamp_utc", "job"]),
            "missing": pd.read_csv(missing) if missing.exists() else pd.DataFrame(columns=["date", "dept"])}


def regime_map(gate: pd.DataFrame) -> dict:
    """게이트 기록의 risk_scale 로 신호일 국면: 1.0 위 / 0.5 아래 / 그 밖 미확인."""
    out = {}
    for d, s in gate.groupby("signal_date")["risk_scale"]:
        v = pd.to_numeric(s, errors="coerce").dropna()
        out[str(d)] = REG_NA if v.empty else (REG_UP if v.iloc[-1] >= 1.0 else REG_DOWN)
    return out


def outcome_table(scores: pd.DataFrame) -> pd.DataFrame:
    """(신호일, 종목) → ret_10·ex_10. 값은 날짜·종목에만 달려 있어 부서와 무관 (score.py 방식)."""
    cols = ["date", "ticker", f"ret_{H}", f"ex_{H}", "ret_5", "ex_5"]
    s = scores[[c for c in cols if c in scores.columns]].copy()
    s = s.sort_values(f"ex_{H}", na_position="first").drop_duplicates(["date", "ticker"], keep="last")
    return s.set_index(["date", "ticker"])


def build_records(data: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """추천 기록(picks)과 관망 기록(watch). 둘 다 공식 채점(ex_10)을 붙인다."""
    ag, feats, out = data["agents"], data["feats"], outcome_table(data["scores"])
    reg = regime_map(data["gate"])
    ag = ag[ag["date"].astype(str) >= CUTOFF].copy()
    ag["date"] = ag["date"].astype(str)
    miss = set(zip(data["missing"]["date"].astype(str), data["missing"]["dept"])) if not data["missing"].empty else set()

    picks = []
    for r in ag.itertuples(index=False):
        f = feats.get(r.date)
        row = f[f["ticker"] == r.ticker] if f is not None else pd.DataFrame()
        atr = float(row["atr_pct"].iloc[0]) if not row.empty and pd.notna(row["atr_pct"].iloc[0]) else math.nan
        sec = str(row["sector"].iloc[0]) if not row.empty and "sector" in row else "미상"
        o = out.loc[(r.date, r.ticker)] if (r.date, r.ticker) in out.index else None
        ex = float(o[f"ex_{H}"]) if o is not None and pd.notna(o[f"ex_{H}"]) else math.nan
        ret = float(o[f"ret_{H}"]) if o is not None and pd.notna(o[f"ret_{H}"]) else math.nan
        picks.append({"date": r.date, "dept": r.dept, "ticker": r.ticker, "score": float(r.score), "sector": sec,
                      "regime": reg.get(r.date, REG_NA), "atr_pct": atr, "ex": ex, "ret": ret})
    picks = pd.DataFrame(picks, columns=["date", "dept", "ticker", "score", "sector", "regime", "atr_pct", "ex", "ret"])
    picks["ex_net"] = picks["ex"] - COST
    picks["R"] = picks["ex_net"] / (stop_atr() * picks["atr_pct"])
    picks["hit"] = (picks["ex_net"] > 0).astype(float).where(picks["ex"].notna())

    # 관망: 그날 특징표에 있었는데 안 고른 종목 중 공식 채점이 있는 것. 애널리스트는 첫 등장일부터 활동, 누락일은 제외.
    first = ag.groupby("dept")["date"].min().to_dict()
    chosen = ag.groupby(["date", "dept"])["ticker"].apply(set).to_dict()
    days = sorted(set(ag["date"]))
    watch = []
    for d in days:
        f = feats.get(d)
        if f is None:
            continue
        for dept, d0 in first.items():
            if d < d0 or (d, dept) in miss:
                continue
            got = chosen.get((d, dept), set())
            for t in set(f["ticker"]) - got:
                if (d, t) in out.index and pd.notna(out.loc[(d, t)][f"ex_{H}"]):
                    watch.append({"date": d, "dept": dept, "ticker": t, "regime": reg.get(d, REG_NA),
                                  "ex": float(out.loc[(d, t)][f"ex_{H}"])})
    watch = pd.DataFrame(watch, columns=["date", "dept", "ticker", "regime", "ex"])
    watch["hit"] = (watch["ex"] <= 0).astype(float)
    return picks, watch


# ───────────────────────── 통계 ─────────────────────────
def block_ci(df: pd.DataFrame, col: str, seed: int = SEED) -> tuple[float, float]:
    """신호일 단위 이동 블록 부트스트랩 (연속 5신호일, 2,000회) 평균의 95% 구간."""
    d = df.dropna(subset=[col])
    if d.empty:
        return math.nan, math.nan
    groups = [g[col].to_numpy(float) for _, g in d.sort_values("date").groupby("date")]
    n = len(groups)
    sums = np.array([g.sum() for g in groups])
    cnts = np.array([len(g) for g in groups])
    blk = min(BLOCK, n)
    nb = math.ceil(n / blk)
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, n - blk + 1, size=(BOOT, nb))
    idx = (starts[:, :, None] + np.arange(blk)[None, None, :]).reshape(BOOT, -1)[:, :n]
    means = sums[idx].sum(1) / cnts[idx].sum(1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return float(lo), float(hi)


def mdd(series: pd.Series) -> float:
    """하루 기여(%)의 누적 곱 자산곡선 최대 낙폭(%, 양수)."""
    if series.empty:
        return math.nan
    eq = np.cumprod(np.r_[1.0, 1 + series.to_numpy(float) / 100])
    return float(((np.maximum.accumulate(eq) - eq) / np.maximum.accumulate(eq)).max() * 100)


def sleeve_mdd(p: pd.DataFrame) -> tuple[float, float]:
    """10칸 돌려쓰기 가상 묶음: 하루 기여 = 그날 추천 평균 순수익 ÷ 10. 같은 방식 SPY 와 함께."""
    d = p.dropna(subset=["ex", "ret"])
    if d.empty:
        return math.nan, math.nan
    g = d.groupby("date")
    own = g.apply(lambda x: (x["ret"] - COST).mean() / H, include_groups=False).sort_index()
    spy = g.apply(lambda x: (x["ret"] - x["ex"]).mean() / H, include_groups=False).sort_index()
    return mdd(own), mdd(spy)


def summarize(p: pd.DataFrame, w: pd.DataFrame | None = None) -> dict:
    done = p.dropna(subset=["ex"])
    s = {"n": int(len(done)), "m": int(done["date"].nunique()), "pending": int(p["ex"].isna().sum()),
         "mean_R": float(done["R"].mean()) if done["R"].notna().any() else math.nan,
         "mean_ex": float(done["ex_net"].mean()) if len(done) else math.nan,
         "hit": float(done["hit"].mean()) if len(done) else math.nan}
    s["ci_lo"], s["ci_hi"] = block_ci(done, "R")
    if len(done):
        pr = (done["score"] / 100).clip(0, 1)
        s["brier"] = float(((pr - done["hit"]) ** 2).mean())
    else:
        s["brier"] = math.nan
    if w is not None:
        s["watch_n"] = int(len(w))
        s["watch_ex"] = float(w["ex"].mean()) if len(w) else math.nan
        s["watch_hit"] = float(w["hit"].mean()) if len(w) else math.nan
        tot = len(done) + len(w)
        s["decision_hit"] = float((done["hit"].sum() + w["hit"].sum()) / tot) if tot else math.nan
        s["select"] = s["mean_ex"] - s["watch_ex"] if len(done) and len(w) else math.nan
        if tot:
            sq = ((done["score"] / 100).clip(0, 1) - done["hit"]) ** 2
            s["brier_all"] = float((sq.sum() + ((WATCH_P - (1 - w["hit"])) ** 2).sum()) / tot)
        else:
            s["brier_all"] = math.nan
    s["mdd"], s["spy_mdd"] = sleeve_mdd(done)
    return s


def enough(s: dict, n: int, m: int) -> bool:
    return s["n"] >= n and s["m"] >= m


def verdict(s: dict, regs: dict) -> tuple[str, str]:
    """기준 문서 5절. regs = {'위': summarize(...), '아래': summarize(...)}"""
    if not enough(s, N_ALL, M_ALL):
        return "판단 보류", f"표본 {s['n']}/{N_ALL}건·{s['m']}/{M_ALL}일"
    if pd.notna(s["mdd"]) and pd.notna(s["spy_mdd"]) and s["mdd"] > s["spy_mdd"] * MDD_MULT:
        return "도태 후보", f"MDD {s['mdd']:.1f}% > SPY {s['spy_mdd']:.1f}%×{MDD_MULT}"
    ok = {k: v for k, v in regs.items() if enough(v, N_REG, M_REG)}
    sel = s.get("select", math.nan)
    if (s["ci_hi"] < 0 and len(ok) == 2 and all(v["mean_R"] < 0 for v in ok.values())
            and pd.notna(sel) and sel <= 0):
        return "도태 후보", "구간 상한<0, 두 국면 모두 음수, 선별력≤0"
    if len(ok) == 1:
        (k, v), = ok.items()
        if v["ci_hi"] < 0:
            return "국면 약점", f"{k} 국면 구간 상한 {v['ci_hi']:+.2f}R (다른 국면 표본 부족)"
    if s["ci_lo"] > 0:
        return "상위 확실", f"구간 하한 {s['ci_lo']:+.2f}R > 0"
    return "유지", "도태·상위 조건 모두 아님"


def league(picks: pd.DataFrame, watch: pd.DataFrame) -> list[dict]:
    rows = []
    for dept in sorted(picks["dept"].unique()):
        p, w = picks[picks["dept"] == dept], watch[watch["dept"] == dept]
        s = summarize(p, w)
        regs = {r: summarize(p[p["regime"] == r], w[w["regime"] == r]) for r in (REG_UP, REG_DOWN)}
        lab, why = verdict(s, regs)
        rows.append({"dept": dept, **s, "regimes": regs, "verdict": lab, "why": why})
    return rows


# ───────────────────────── 분열 감지 ─────────────────────────
def fission(picks: pd.DataFrame, overall: dict) -> list[dict]:
    """애널리스트 × 섹터·국면 칸에서 꾸준히 강한 곳 → 신규 전문 애널리스트 후보 (제안만)."""
    out = []
    for (dept, kind, key), g in [((d, "섹터", k), g) for (d, k), g in picks.groupby(["dept", "sector"])] + \
                                [((d, "국면", k), g) for (d, k), g in picks.groupby(["dept", "regime"])]:
        s = summarize(g)
        if not enough(s, N_CELL, M_CELL):
            continue
        base = overall.get(dept, math.nan)
        if s["ci_lo"] > 0 and (pd.isna(base) or s["mean_R"] > base):
            out.append({"dept": dept, "kind": kind, "key": key, "n": s["n"], "m": s["m"],
                        "mean_R": s["mean_R"], "ci_lo": s["ci_lo"], "ci_hi": s["ci_hi"]})
    return out


def fission_near(picks: pd.DataFrame) -> list[dict]:
    """표본 미달이지만 평균이 높은 칸 (관찰용, 판정 아님)."""
    rows = []
    for col, kind in (("sector", "섹터"), ("regime", "국면")):
        for (dept, key), g in picks.dropna(subset=["R"]).groupby(["dept", col]):
            rows.append({"dept": dept, "kind": kind, "key": key, "n": len(g), "m": g["date"].nunique(),
                         "mean_R": float(g["R"].mean())})
    rows.sort(key=lambda r: -r["mean_R"])
    return [r for r in rows if r["n"] >= 3][:5]


# ───────────────────────── 변이 ─────────────────────────
MUTATIONS = {
    "M1": ("관망 문턱", "확신이 낮은 추천을 줄여 관망을 늘리면 적중률·Brier 가 좋아지는지"),
    "M2": ("보유 기간", "채점 보유 기간(10거래일)에 맞춘 짧은 시야가 성과를 바꾸는지"),
    "M3": ("손절 폭(변동성 회피)", "변동성 큰 종목을 빼서 손절(−1R) 빈도를 줄이는지"),
    "M4": ("국면 대응", "200일선 아래 종목 감점이 하락 국면 손실을 줄이는지"),
}


def mutate_text(prompt: str, code: str) -> tuple[str, str] | None:
    """한 요소만 바꾼 지침과 '무엇을 바꿨나' 한 줄. 적용할 수 없으면 None."""
    if code == "M1":
        return prompt.rstrip() + "\n\n관망 문턱: 확신 점수 70 미만 종목은 고르지 않고 관망한다 (조건에 맞는 종목이 없으면 빈 목록).\n", \
            "관망 문턱 추가: 확신 점수 70 미만은 관망"
    if code == "M2":
        m = re.search(r"보유 기간은\s*(\d+)\s*~\s*(\d+)\s*거래일", prompt)
        if not m or (m.group(1), m.group(2)) == ("5", "15"):
            return None
        return prompt[:m.start()] + "보유 기간은 5~15거래일" + prompt[m.end():], \
            f"보유 기간 {m.group(1)}~{m.group(2)} → 5~15거래일"
    if code == "M3":
        m = re.search(r"atr_pct\s*>\s*(\d+(?:\.\d+)?)\s*%", prompt)
        if m:
            new = round(float(m.group(1)) * 2 / 3, 1)
            return prompt[:m.start(1)] + f"{new:g}" + prompt[m.end(1):], f"변동성 회피 atr_pct > {m.group(1)}% → {new:g}%"
        return prompt.rstrip() + "\n\n변동성 회피: atr_pct > 4% 종목은 고르지 않는다 (손절폭이 너무 넓어짐).\n", \
            "변동성 회피 추가: atr_pct > 4% 제외"
    if code == "M4":
        return prompt.rstrip() + "\n\n국면 대응: dist_ma200 < 0 종목은 점수를 10점 낮춘다.\n", \
            "국면 대응 추가: 200일선 아래 종목 10점 감점"
    raise ValueError(code)


def pick_parent(rows: list[dict]) -> dict | None:
    ok = [r for r in rows if r["n"] >= PARENT_MIN_N and pd.notna(r["mean_R"])]
    return max(ok, key=lambda r: (r["mean_R"], r["hit"])) if ok else None


def overfit_flag(base: dict, after: dict, parent_after: dict | None = None) -> str:
    """기준 6-4절. base = 생성일 전 성적, after = 생성일 이후 성적."""
    if after["n"] < OVERFIT_MIN_N:
        return f"이후 기간 표본 부족 ({after['n']}/{OVERFIT_MIN_N})"
    if pd.notna(base["mean_R"]) and base["mean_R"] > 0 and after["mean_R"] < 0:
        return "과최적화 의심 (기준 기간 +, 이후 −)"
    if parent_after and parent_after["n"] >= OVERFIT_MIN_N and after["mean_R"] < parent_after["mean_R"] - OVERFIT_GAP_R:
        return f"과최적화 의심 (부모보다 {parent_after['mean_R'] - after['mean_R']:.2f}R 나쁨)"
    return "이상 없음"


def baseline_calls(usage: pd.DataFrame, days: int = 10) -> float:
    """최근 10일(호출 기록이 있는 날) 애널리스트 하루 호출 중앙값."""
    u = usage[usage["job"].astype(str).str.startswith("analyst:")]
    if u.empty:
        return 0.0
    per = u.groupby(u["timestamp_utc"].astype(str).str[:10]).size().sort_index().tail(days)
    return float(per.median())


def weekly_call_cap(base: float) -> int:
    return int(math.floor(base * COST_SHARE * 5 + 1e-9))


# ───────────────────────── 앙상블 그림자 장부 ─────────────────────────
def _bday(d: str, k: int) -> pd.Timestamp:
    return pd.Timestamp(d) + pd.offsets.BDay(k)


def ensemble_entries(picks: pd.DataFrame, desk: pd.DataFrame) -> dict[str, list[tuple[str, str]]]:
    """책마다 (신호일, 종목) 목록. 성적 가중은 그날까지 채점이 끝난 기록만 쓴다 (미래 정보 없음)."""
    books: dict[str, list] = {"다수결(2명 이상)": [], "성적 가중 투표": [], "현재 데스크": []}
    for dept in sorted(picks["dept"].unique()):
        books[f"단독 {dept}"] = []
    for d in sorted(picks["date"].unique()):
        day = picks[picks["date"] == d]
        cnt = day.groupby("ticker")["dept"].nunique()
        books["다수결(2명 이상)"] += [(d, t) for t in sorted(cnt[cnt >= 2].index)]
        known = picks[(picks["ex"].notna()) & (picks["date"].map(lambda x: _bday(x, H + 1) <= pd.Timestamp(d)))]
        w = known.groupby("dept")["R"].mean().clip(lower=0).to_dict()
        if not w or sum(w.values()) <= 0:
            w = {k: 1.0 for k in day["dept"].unique()}
        sc = day.assign(v=day["dept"].map(lambda k: w.get(k, 0.0)) * day["score"] / 100).groupby("ticker")["v"].sum()
        sc = sc[sc > 0].sort_values(ascending=False, kind="stable").head(WEIGHTED_TOP)
        books["성적 가중 투표"] += [(d, t) for t in sc.index]
        books["현재 데스크"] += [(d, t) for t in desk[desk["date"] == d]["ticker"]]
        for dept, g in day.groupby("dept"):
            books[f"단독 {dept}"] += [(d, t) for t in g["ticker"]]
    return books


def simulate(entries: list[tuple[str, str]], out: pd.DataFrame) -> dict:
    """현금 한도 장부: 한 종목 = 진입 시점 자산의 10%, 매수 금액 ≤ 현금 (모자라면 수량 축소), 청산일에 현금 회수."""
    cash, open_pos, closed, shrunk, skipped, cash_min = BOOK_START, [], [], 0, 0, BOOK_START
    ev = sorted((_bday(d, 1), d, t) for d, t in entries)
    for entry, d, t in ev:
        keep = []
        for p in open_pos:                          # 이 진입 전에 끝난 포지션 정리
            if p["exit"] < entry and pd.notna(p["ret"]):
                cash += p["amt"] * (1 + (p["ret"] - COST) / 100)
                closed.append(p)
            else:
                keep.append(p)
        open_pos = keep
        equity = cash + sum(p["amt"] for p in open_pos)   # 열린 포지션은 원가 평가 (일별 가격 없음)
        want = equity * BOOK_SLOT
        amt = min(want, cash)
        if amt <= 0:
            skipped += 1
            continue
        shrunk += amt < want
        cash -= amt
        cash_min = min(cash_min, cash)
        o = out.loc[(d, t)] if (d, t) in out.index else None
        ret = float(o[f"ret_{H}"]) if o is not None and pd.notna(o[f"ret_{H}"]) else math.nan
        ex = float(o[f"ex_{H}"]) if o is not None and pd.notna(o[f"ex_{H}"]) else math.nan
        open_pos.append({"date": d, "ticker": t, "amt": amt, "exit": _bday(d, H), "ret": ret, "ex": ex})
    for p in list(open_pos):                        # 채점 끝난 것은 끝에 정리
        if pd.notna(p["ret"]):
            cash += p["amt"] * (1 + (p["ret"] - COST) / 100)
            closed.append(p)
            open_pos.remove(p)
    equity = cash + sum(p["amt"] for p in open_pos)
    c = pd.DataFrame(closed)
    return {"trades": len(closed), "days": int(c["date"].nunique()) if len(c) else 0, "open": len(open_pos),
            "ret_pct": (equity / BOOK_START - 1) * 100,
            "mean_net": float((c["ret"] - COST).mean()) if len(c) else math.nan,
            "mean_ex_net": float((c["ex"] - COST).mean()) if len(c) else math.nan,
            "hit": float(((c["ex"] - COST) > 0).mean()) if len(c) else math.nan,
            "shrunk": int(shrunk), "skipped": skipped, "cash_min": cash_min,
            "verdict": "판단 보류" if len(closed) < N_ALL or (c["date"].nunique() if len(c) else 0) < M_ALL else "기록"}


def ensemble(picks: pd.DataFrame, scores: pd.DataFrame) -> dict:
    desk = scores[scores["dept"] == "analyst-desk"][["date", "ticker"]].astype(str)
    desk = desk[desk["date"] >= CUTOFF]
    out = outcome_table(scores)
    # SPY 비교: 신호일마다 SPY 를 1건 산 것으로 본다 (SPY 10일 수익 = ret_10 − ex_10, 그날 채점 종목 평균)
    s = scores.dropna(subset=[f"ex_{H}", f"ret_{H}"]).astype({"date": str})
    s = s[s["date"] >= CUTOFF]
    spy = (s[f"ret_{H}"] - s[f"ex_{H}"]).groupby(s["date"]).mean()
    extra = pd.DataFrame({"date": spy.index, "ticker": "SPY", f"ret_{H}": spy.values, f"ex_{H}": 0.0})
    out = pd.concat([out, extra.set_index(["date", "ticker"])])
    books = ensemble_entries(picks, desk)
    books["SPY (같은 날 1건)"] = [(d, "SPY") for d in sorted(picks["date"].unique())]
    return {k: simulate(v, out) for k, v in books.items()}
