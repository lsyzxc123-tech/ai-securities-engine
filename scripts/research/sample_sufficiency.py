"""R-020-1 표본 충분성 표 — 필요한 관측 수(MinTRL) + 과최적화 확률(PBO). 기록용, 판정 권한 없음.

기준: research/prereg/R-020-1.md (결과 전 고정 — 이 파일의 상수는 그 문서 값 그대로, 바꾸려면 새 번호).
읽기만 한다: 장부 폴더의 shadow_book.csv · agent_scores.csv, data/research/books_daily.csv. 쓰는 곳은 --out 으로 준 문서 1개뿐.
AI 호출 0, 시세 조회 0, 새 라이브러리 0 (pandas·numpy·표준 라이브러리).

사전 등록이 정하지 않아 여기서 정한 계산 세부 (값이 아니라 계산 방법 — 결과 보기 전 2026-12-02 고정):
  - 치우침·첨도는 모집단 적률(m3/m2^1.5, m4/m2^2). 샤프의 표준편차는 표본 표준편차(n−1) — 사전 등록 2절.
  - 애널리스트 신호일 값: 그날 ex_10 이 채점된 추천 중 점수 높은 순 5개(동점은 파일 순서, 5개 미만이면 있는 만큼) 평균 − 0.20.
  - 섀도 장부 묶음: 청산 거래만, Σ계획 1R 이 0 이하인 묶음은 뺀다 (뺀 수를 표에 적음).
  - PBO: 표준편차 0 인 변형의 성적은 0. 안쪽 1등 동점은 표의 왼쪽 변형. 일별 수익률 = 자산의 전일 대비 변화율(첫날 제외).

사용: python scripts/research/sample_sufficiency.py [--out docs/research/표본충분성_현황.md]
"""
from __future__ import annotations

import argparse
import math
import subprocess
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
KST = timezone(timedelta(hours=9))

# ── 사전 등록 고정 값 (R-020-1 2·3절) ──
Z95 = 1.645          # 신뢰 95% 한쪽
SR_STAR = 0.0        # 기준 샤프
MIN_OBS = 10         # 관측 10개 미만 → 계산 불가
TOP = 5              # 신호일 점수 상위 5개
COST = 0.20          # 왕복 비용 %p
PBO_S = 8            # 조각 수 (조합 70개)
PBO_MIN_DAYS = 40
PBO_MIN_VARIANTS = 4
PBO_FEW_VARIANTS = 10

NA_FEW = "계산 불가 (표본 10개 미만)"
NA_SR = "계산 불가 (관측 성적이 기준 이하 — 건수를 늘려도 증명되지 않음)"
NA_SD = "계산 불가 (표준편차 0)"
NA_NO_DAILY = "계산 불가 (일별 자료 없음)"
NOTE_FEW_VARIANTS = "참고 (변형 수 적어 순위가 거칠다)"


# ---------- MinTRL ----------
def min_trl(values) -> dict:
    """관측 값 목록 → {n, sr, skew, kurt, mintrl, need, short, note}. 계산 못 하면 note 에 사유, 숫자 칸은 None."""
    x = np.asarray([v for v in values if v is not None and not (isinstance(v, float) and math.isnan(v))], dtype=float)
    out = {"n": int(len(x)), "sr": None, "skew": None, "kurt": None, "mintrl": None, "need": None, "short": None, "note": ""}
    if len(x) < MIN_OBS:
        out["note"] = NA_FEW
        return out
    sd = float(x.std(ddof=1))
    if sd == 0:
        out["note"] = NA_SD
        return out
    sr = float(x.mean()) / sd
    d = x - x.mean()
    m2 = float((d ** 2).mean())
    out["sr"] = sr
    out["skew"] = float((d ** 3).mean()) / m2 ** 1.5
    out["kurt"] = float((d ** 4).mean()) / m2 ** 2
    if sr <= SR_STAR:
        out["note"] = NA_SR
        return out
    m = 1 + (1 - out["skew"] * sr + ((out["kurt"] - 1) / 4) * sr ** 2) * (Z95 / (sr - SR_STAR)) ** 2
    out["mintrl"] = m
    out["need"] = int(math.ceil(m))
    out["short"] = max(0, int(math.ceil(m - len(x))))
    return out


# ---------- 관측 만들기 ----------
def book_closed(book: pd.DataFrame) -> pd.DataFrame:
    b = book[book["status"] == "closed"].copy()
    b["pnl_usd"] = pd.to_numeric(b["pnl_usd"], errors="coerce")
    b["risk_usd"] = pd.to_numeric(b["risk_usd"], errors="coerce")
    return b.dropna(subset=["pnl_usd", "risk_usd"])


def book_bundles(book: pd.DataFrame) -> tuple[pd.Series, int]:
    """진입 묶음(같은 진입일 = 1개) 값 = Σ손익 ÷ Σ계획 1R. (값, Σ1R≤0 이라 뺀 묶음 수)"""
    g = book_closed(book).groupby("entry_date")[["pnl_usd", "risk_usd"]].sum().sort_index()
    bad = int((g["risk_usd"] <= 0).sum())
    g = g[g["risk_usd"] > 0]
    return g["pnl_usd"] / g["risk_usd"], bad


def book_trades(book: pd.DataFrame) -> pd.Series:
    b = book_closed(book)
    b = b[b["risk_usd"] > 0]
    return b["pnl_usd"] / b["risk_usd"]


def analyst_days(scores: pd.DataFrame) -> dict[str, pd.Series]:
    """부서(애널리스트)별 신호일 값 = 그날 점수 상위 5개 ex_10 평균 − 0.20."""
    s = scores.copy()
    s["ex_10"] = pd.to_numeric(s["ex_10"], errors="coerce")
    s["score"] = pd.to_numeric(s["score"], errors="coerce")
    s = s.dropna(subset=["ex_10", "score"])
    out = {}
    for dept, g in s.groupby("dept", sort=True):
        top = g.sort_values("score", ascending=False, kind="stable").groupby("date", sort=True).head(TOP)
        out[dept] = top.groupby("date", sort=True)["ex_10"].mean() - COST
    return out


def analyst_picks(scores: pd.DataFrame) -> dict[str, pd.Series]:
    s = scores.copy()
    s["ex_10"] = pd.to_numeric(s["ex_10"], errors="coerce")
    s = s.dropna(subset=["ex_10"])
    return {dept: g["ex_10"] - COST for dept, g in s.groupby("dept", sort=True)}


# ---------- PBO (CSCV) ----------
def _perf(block: np.ndarray) -> np.ndarray:
    sd = block.std(axis=0, ddof=1)
    return np.where(sd > 0, block.mean(axis=0) / np.where(sd > 0, sd, 1.0), 0.0)


def pbo_core(ret: pd.DataFrame, s: int = PBO_S) -> dict:
    """날짜(행) × 변형(열) 수익률 표 → {pbo, combos, days_used, dropped}. 조건 검사는 pbo() 가 한다."""
    r = ret.dropna().to_numpy(dtype=float)
    drop = len(r) % s
    r = r[drop:]                                   # 가장 오래된 날부터 버림
    parts = np.array_split(r, s)
    n = r.shape[1]
    lam = []
    for inside in combinations(range(s), s // 2):
        a = np.vstack([parts[i] for i in inside])
        b = np.vstack([parts[i] for i in range(s) if i not in inside])
        best = int(np.argmax(_perf(a)))            # 동점은 왼쪽 변형
        rank = pd.Series(_perf(b)).rank(method="average").to_numpy()[best]   # 1 = 꼴찌
        w = rank / (n + 1)
        lam.append(math.log(w / (1 - w)))
    lam = np.array(lam)
    return {"pbo": float((lam <= 0).mean()), "combos": int(len(lam)), "days_used": int(len(r)), "dropped": int(drop)}


def pbo(ret: pd.DataFrame | None) -> dict:
    if ret is None:
        return {"pbo": None, "note": NA_NO_DAILY, "days": 0, "variants": 0}
    r = ret.dropna()
    days, n = len(r), r.shape[1]
    if days < PBO_MIN_DAYS or n < PBO_MIN_VARIANTS:
        why = []
        if days < PBO_MIN_DAYS:
            why.append(f"거래일 {days}일 < {PBO_MIN_DAYS}일")
        if n < PBO_MIN_VARIANTS:
            why.append(f"변형 {n}개 < {PBO_MIN_VARIANTS}개")
        return {"pbo": None, "note": "계산 불가 (" + ", ".join(why) + ")", "days": days, "variants": n}
    out = pbo_core(r)
    out.update(days=days, variants=n, note=NOTE_FEW_VARIANTS if n < PBO_FEW_VARIANTS else "")
    return out


def books_returns(daily: pd.DataFrame) -> pd.DataFrame:
    """books_daily.csv → 날짜 × 변형(V0~V3) 일별 수익률 (자산 전일 대비, 첫날 제외)."""
    eq = daily.pivot_table(index="date", columns="book", values="equity", aggfunc="last").sort_index()
    return eq.pct_change().iloc[1:]


# ---------- 표 ----------
def _f(v, nd=3):
    return "—" if v is None else f"{v:.{nd}f}"


def _row(name, unit, m, extra=""):
    if m["note"] and m["mintrl"] is None:
        res = m["note"]
    else:
        res = f"현재 {m['n']} / 필요 {m['need']} / 모자람 {m['short']}"
    return f"| {name} | {unit} | {m['n']} | {_f(m['sr'])} | {_f(m['skew'], 2)} | {_f(m['kurt'], 2)} | {res} |{extra}"


def build(repo: Path = REPO, commit: str = "N/A", now: str = "N/A") -> str:
    book = pd.read_csv(repo / "ledger" / "shadow_book.csv")
    scores = pd.read_csv(repo / "ledger" / "agent_scores.csv")
    daily_p = repo / "data/research/books_daily.csv"
    L = ["# 표본 충분성 현황 (R-020-1, 기록용 — 판정 권한 없음)", "",
         f"- 만든 시각: {now} · 기준 커밋 `{commit}` · 기준: `research/prereg/R-020-1.md` (결과 전 고정)",
         "- 읽는 법: '필요'는 지금 성적이 그대로 이어진다고 볼 때, 운이 아니라고 95% 로 말하는 데 필요한 관측 수다. 결론 문구는 없다 (숫자 또는 '계산 불가'만).",
         "- 이 표로 게이트·비중·승격·도태·회의 기준을 바꾸지 않는다.", "",
         "## 1. MinTRL — 필요한 관측 수 (기준 샤프 0, 95% 한쪽)",
         "| 대상 | 관측 단위 | 관측 수 | 샤프(관측당) | 치우침 | 첨도 | 결과 |", "|---|---|---|---|---|---|---|"]
    bundles, bad = book_bundles(book)
    L.append(_row("섀도 장부", "**진입 묶음** (주)", min_trl(bundles)))
    L.append(_row("섀도 장부", "거래 1건 R (기록만)", min_trl(book_trades(book))))
    days, picks = analyst_days(scores), analyst_picks(scores)
    for dept in sorted(days):
        L.append(_row(dept, "**신호일** (주)", min_trl(days[dept])))
        L.append(_row(dept, "추천 1건 (기록만)", min_trl(picks[dept])))
    if bad:
        L += ["", f"- Σ계획 1R 이 0 이하라 뺀 묶음: {bad}개"]
    L += ["", "## 2. PBO — 과최적화 확률 (CSCV, S = 8)",
          "| 변형 묶음 | 거래일 | 변형 수 | PBO | 비고 |", "|---|---|---|---|---|"]
    r1 = pbo(books_returns(pd.read_csv(daily_p)) if daily_p.exists() else None)
    for name, r in [("① 대안 규칙 V0~V3", r1), ("② 손절 S1·S2 + 현행", pbo(None)), ("③ 비중 공식 S0·A·B·C", pbo(None))]:
        val = "—" if r["pbo"] is None else f"{r['pbo']:.2f} (조합 {r['combos']}개, 쓴 날 {r['days_used']}일)"
        L.append(f"| {name} | {r['days']} | {r['variants']} | {val} | {r['note']} |")
    L += ["", "- ②·③ 은 일별 수익률이 저장돼 있지 않다 (`research_b.json`·`weight_sim.json` 은 요약 값만).", ""]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    try:
        commit = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip() or "N/A"
    except OSError:
        commit = "N/A"
    text = build(REPO, commit, datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"))
    if a.out:
        p = Path(a.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        print(f"저장: {p}")
    else:
        print(text)


if __name__ == "__main__":
    main()
