"""R-021-1·R-021-2 점수 순서 비교 (연구용, 읽기 전용) — 사전 등록 research/prereg/R-021-1.md (고정 688762a, 2026-11-29 00:04 KST)·R-021-2.md (고정 9478f6b, 2026-11-30 00:29 KST) 그대로.
두 연구를 같은 자료로 따로 계산해 나란히 적는다. R-021-2 는 후보 n_d ≥ 3 인 날을 넣고 k = min(5, ⌊n_d/2⌋) — 나머지는 R-021-1 과 같다.

같은 날 같은 부서 후보 중 A 점수 높은 k개 · B 후보 전체 동일 비중 · C 무작위 k개(1,000번)를 비교한다.
  k = min(5, n_d), n_d < 6 인 날은 뺀다. D_d = A 평균 − B 평균 (%p).
  공식 표본: 신호일 2026-12-01 이후, h = 10 채점이 끝난 날. 그 전 날짜는 '참고, 이미 본 자료'.
  판정(earnings-ai, h = 10): 신호일 수·A 종목 수가 사전 등록 표본 기준(비공개 firm/engine_params.yaml) 이상일 때만. D_d 평균의 95% 구간
  (연속 5 신호일 블록 다시 뽑기 10,000번, 씨앗 0) 전체가 0 위면 '기준 충족', 아니면 '기준 미충족'.
읽기: 채점 장부 scores.csv (읽기만)   쓰기: docs/research/점수순서_R-021-1.md, data/research/score_order.json
AI 호출 없음, 비용 $0. 기록용 — 이 결과로 게이트 순서·비중·문턱을 바꾸지 않는다.

구현에서 정한 해석 (사전 등록에 글자로 없는 것 — 결과를 보기 전에 정함):
  - '채점이 끝난 날' = 그날 후보 중 ex_h 가 하나라도 있는 날 (같은 날 후보는 진입·청산일이 같다).
    그날 ex_h 가 빈 후보는 시세 없음으로 보고 후보군에서 빼고 건수를 적는다.
  - C 의 백분위 = (A 보다 낮은 뽑기 수 + 같은 뽑기 수 × 0.5) / 1,000 × 100.
  - 블록 다시 뽑기는 Time Machine(tm_report.day_block_index)과 같은 방식, 씨앗만 사전 등록대로 0.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_params as EP  # noqa: E402  (못 읽으면 실행을 멈춤)

PRIMARY = "earnings-ai"
RECORD_ONLY = ["analyst-desk", "chart-rules", "swing-lab"]
TOP_K, MIN_N = 5, 6
PREREG_COMMIT = {"R-021-1": "688762a", "R-021-2": "9478f6b"}
# 사전 등록별 (포함 최소 후보 수, k 공식). R-021-2 는 research/prereg/R-021-2.md 3절 (고정 커밋 9478f6b, 2026-11-30 00:29 KST)
STUDIES = {
    "R-021-1": (MIN_N, lambda n: min(TOP_K, n)),
    "R-021-2": (3, lambda n: min(TOP_K, n // 2)),
}
H_MAIN, H_EXTRA = 10, 5
OFFICIAL_FROM = "2026-12-01"
# 판정 표본 기준은 비공개 firm/engine_params.yaml `research.score_order` (사전 등록 원문 그대로)
MIN_DAYS, MIN_PICKS = EP.param("research", "score_order", "min_days"), EP.param("research", "score_order", "min_picks")
N_RANDOM = 1000                 # C: 씨앗 0~999
N_BOOT, BOOT_SEED, BLOCK = 10_000, 0, 5

SCORES = Path("ledger") / "scores.csv"
OUT_MD = Path("docs/research/점수순서_R-021-1.md")
OUT_JSON = Path("data/research/score_order.json")


def top_k_mean(scores: np.ndarray, ex: np.ndarray, k: int) -> float:
    """A: 점수 높은 k개 평균. 경계 동점 무리는 남은 자리만큼 무리 평균으로 나눠 갖는다 (기대값)."""
    order = np.argsort(-scores, kind="stable")
    s, x = scores[order], ex[order]
    edge = s[k - 1]
    above = s > edge
    tie = s == edge
    left = k - int(above.sum())
    return float((x[above].sum() + left * x[tie].mean()) / k)


def random_means(ex: np.ndarray, k: int, n: int = N_RANDOM) -> np.ndarray:
    """C: 씨앗 0~n−1 각각으로 k개를 겹치지 않게 뽑은 평균."""
    return np.array([ex[np.random.default_rng(s).choice(len(ex), size=k, replace=False)].mean() for s in range(n)])


def percentile_of(a: float, draws: np.ndarray) -> float:
    return float(((draws < a).sum() + 0.5 * (draws == a).sum()) / len(draws) * 100)


def daily(df: pd.DataFrame, dept: str, h: int, study: str = "R-021-1") -> tuple[pd.DataFrame, dict]:
    """부서·보유기간별 신호일 표. 반환: (날짜 표, 뺀 것 건수)."""
    col = f"ex_{h}"
    min_n, k_of = STUDIES[study]
    d = df[df["dept"] == dept].copy()
    if dept == PRIMARY:
        d = d[d["score"] > 0]            # 음수는 거부권 목록 — 매수 후보 아님
    rows, skip = [], {"pending_days": 0, "small_days": 0, "no_price_rows": 0}
    for date, g in d.groupby("date", sort=True):
        done = g[col].notna()
        if not done.any():
            skip["pending_days"] += 1
            continue
        skip["no_price_rows"] += int((~done).sum())
        g = g[done]
        n = len(g)
        if n < min_n:
            skip["small_days"] += 1
            continue
        k = k_of(n)
        sc, ex = g["score"].to_numpy(float), g[col].to_numpy(float)
        a, b = top_k_mean(sc, ex, k), float(ex.mean())
        rows.append({"date": date, "n": n, "k": k, "A": round(a, 4), "B": round(b, 4), "D": round(a - b, 4),
                     "pct": round(percentile_of(a, random_means(ex, k)), 2),
                     "official": date >= OFFICIAL_FROM})
    cols = ["date", "n", "k", "A", "B", "D", "pct", "official"]
    return pd.DataFrame(rows, columns=cols), skip


def block_index(rng: np.random.Generator, m: int, block: int = BLOCK, n_boot: int = N_BOOT) -> np.ndarray:
    """연속 block 신호일 묶음을 뽑아 이어 붙여 m 일을 만든다 (tm_report.day_block_index 와 같은 방식)."""
    b = min(block, m)
    nb = -(-m // b)
    starts = rng.integers(0, m - b + 1, size=(n_boot, nb))
    return (starts[:, :, None] + np.arange(b)[None, None, :]).reshape(n_boot, nb * b)[:, :m]


def ci(d: np.ndarray) -> tuple[float, float] | tuple[None, None]:
    if len(d) < 2 * BLOCK:
        return None, None
    means = d[block_index(np.random.default_rng(BOOT_SEED), len(d))].mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return round(float(lo), 4), round(float(hi), 4)


def summarize(t: pd.DataFrame, judge: bool) -> dict:
    """t: 한 구간(공식 또는 참고)의 날짜 표. judge=True 면 결론 문구까지."""
    d = t["D"].to_numpy(float)
    days, picks = len(t), int(t["k"].sum())
    lo, hi = ci(d)
    out = {"days": days, "picks": picks, "mean_D": round(float(d.mean()), 4) if days else None,
           "ci_lo": lo, "ci_hi": hi,
           "neg_day_share": round(float((d < 0).mean()), 4) if days else None,
           "median_pct": round(float(t["pct"].median()), 2) if days else None}
    if judge:
        if days < MIN_DAYS or picks < MIN_PICKS:
            out["verdict"] = "판단 보류"
        elif lo is not None and lo > 0:
            out["verdict"] = "기준 충족"
        else:
            out["verdict"] = "기준 미충족"
            out["all_below_zero"] = bool(hi is not None and hi < 0)
    return out


def score_table(df: pd.DataFrame, dept: str, h: int, official: bool) -> list[dict]:
    col = f"ex_{h}"
    d = df[(df["dept"] == dept) & df[col].notna()]
    if dept == PRIMARY:
        d = d[d["score"] > 0]
    d = d[(d["date"] >= OFFICIAL_FROM) == official]
    g = d.groupby("score")[col].agg(["size", "mean"]).reset_index()
    return [{"score": float(r.score), "n": int(r.size), "mean": round(float(r.mean), 3)} for r in g.itertuples()]


def analyze(df: pd.DataFrame, study: str = "R-021-1") -> dict:
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    res = {"prereg": study, "official_from": OFFICIAL_FROM, "min_days": MIN_DAYS, "min_picks": MIN_PICKS,
           "top_k": TOP_K, "min_n": STUDIES[study][0], "n_random": N_RANDOM, "n_boot": N_BOOT, "boot_seed": BOOT_SEED, "block": BLOCK,
           "last_signal": df["date"].max() if len(df) else None, "groups": []}
    for dept in [PRIMARY] + RECORD_ONLY:
        for h in (H_MAIN, H_EXTRA):
            t, skip = daily(df, dept, h, study)
            off = t["official"].astype(bool)
            judge = dept == PRIMARY and h == H_MAIN
            if study != "R-021-1":       # R-021-2 4절: n_d ≥ 6 인 날만 따로 본 숫자 (대조용, 판정과 무관)
                skip["official_n6_only"] = summarize(t[off & (t["n"] >= MIN_N)], False)
            res["groups"].append({
                "dept": dept, "h": h, "role": "판정" if judge else "기록만", "skip": skip,
                "official": summarize(t[off], judge),
                "reference": summarize(t[~off], False),
                "scores_official": score_table(df, dept, h, True),
                "scores_reference": score_table(df, dept, h, False),
                "days": t.to_dict("records"),
            })
    return res


def _f(x, nd=2):
    return "N/A" if x is None else f"{x:+.{nd}f}"


def render(res: dict) -> str:
    sid = res["prereg"]
    k_rule = "k = min(5, n_d)" if sid == "R-021-1" else "k = min(5, ⌊n_d/2⌋)"
    L = [f"# {sid} 점수 순서 비교 현황 (기록용)", "",
         f"- 사전 등록: `research/prereg/{sid}.md` (고정 커밋 `{PREREG_COMMIT[sid]}`) · 도구: `scripts/research/score_order.py` · {k_rule}",
         f"- 마지막 신호일(장부): {res['last_signal']} · 공식 표본은 신호일 {res['official_from']} 이후, h=10 채점이 끝난 날만",
         f"- 최소 표본: 신호일 {res['min_days']}일 + A 종목 {res['min_picks']}건 (n_d ≥ {res['min_n']} 인 날만)",
         "- 이 숫자로 게이트 순서·비중·문턱을 바꾸지 않는다. 판정 전 중간 점검은 숫자만 본다.", ""]
    main = res["groups"][0]
    o = main["official"]
    L += ["## 판정 (earnings-ai, h=10)", "",
          f"**{o['verdict']}** — 공식 신호일 {o['days']}일 · A 종목 {o['picks']}건 · D 평균 {_f(o['mean_D'])} %p · "
          f"95% 구간 [{_f(o['ci_lo'])}, {_f(o['ci_hi'])}]"]
    if o.get("all_below_zero"):
        L.append("- 사실: 구간 전체가 0 보다 아래 (점수 순이 동일 비중보다 나빴음)")
    n6 = main["skip"].get("official_n6_only")
    if n6 is not None:
        L.append(f"- 대조(판정과 무관): n_d ≥ 6 인 날만 — 신호일 {n6['days']}일 · A {n6['picks']}건 · D 평균 {_f(n6['mean_D'])} %p · "
                 f"95% 구간 [{_f(n6['ci_lo'])}, {_f(n6['ci_hi'])}]")
    L += ["", "## 구간별 요약", "",
          "| 부서 | h | 역할 | 구분 | 신호일 | A 건수 | D 평균 %p | 95% 구간 | D<0 비율 | A 무작위 백분위 중앙값 |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for g in res["groups"]:
        for name, s in (("공식", g["official"]), ("참고(이미 본 자료)", g["reference"])):
            share = "N/A" if s["neg_day_share"] is None else f"{s['neg_day_share']:.0%}"
            med = "N/A" if s["median_pct"] is None else f"{s['median_pct']:.1f}"
            L.append(f"| {g['dept']} | {g['h']} | {g['role']} | {name} | {s['days']} | {s['picks']} | {_f(s['mean_D'])} | "
                     f"[{_f(s['ci_lo'])}, {_f(s['ci_hi'])}] | {share} | {med} |")
    L += ["", "뺀 것 (전체 기간): 채점 대기 날 / 후보 수 미달 날 / 시세 없는 후보 줄", ""]
    for g in res["groups"]:
        s = g["skip"]
        L.append(f"- {g['dept']} h={g['h']}: {s['pending_days']}일 / {s['small_days']}일 (후보 {res['min_n']}개 미만) / {s['no_price_rows']}줄")
    L += ["", f"## 점수별 평균 (earnings-ai, h=10, 판정과 무관)", "", "| 구분 | 점수 | 건수 | 평균 ex_10 %p |", "|---|---|---|---|"]
    for name, key in (("공식", "scores_official"), ("참고", "scores_reference")):
        for r in main[key]:
            L.append(f"| {name} | {r['score']:g} | {r['n']} | {r['mean']:+.2f} |")
    L += ["", "## 신호일별 (earnings-ai, h=10)", "", "| 날짜 | 구분 | n_d | A | B | D | A 무작위 백분위 |", "|---|---|---|---|---|---|---|"]
    for r in main["days"]:
        L.append(f"| {r['date']} | {'공식' if r['official'] else '참고'} | {r['n']} | {r['A']:+.2f} | {r['B']:+.2f} | {r['D']:+.2f} | {r['pct']:.1f} |")
    return "\n".join(L) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--scores", default=str(SCORES))
    ap.add_argument("--out-md", default=str(OUT_MD))
    ap.add_argument("--out-json", default=str(OUT_JSON))
    ap.add_argument("--print-only", action="store_true", help="파일을 쓰지 않고 화면에만")
    args = ap.parse_args()
    df = pd.read_csv(args.scores)
    res = {sid: analyze(df, sid) for sid in STUDIES}
    md = "\n---\n\n".join(render(r) for r in res.values())
    if args.print_only:
        print(md)
        return
    for p, text in ((Path(args.out_md), md), (Path(args.out_json), json.dumps(res, ensure_ascii=False, indent=1))):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    for sid, r in res.items():
        o = r["groups"][0]["official"]
        print(f"{sid}: {o['verdict']} (공식 신호일 {o['days']}일, A {o['picks']}건)")
    print(f"→ {args.out_md}, {args.out_json}")


if __name__ == "__main__":
    main()
