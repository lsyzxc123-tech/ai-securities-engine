"""부서 채점판 (연구용, 읽기 전용) — 비중과 무관하게 전 부서의 채점 표본·성적·신뢰구간·진행도를 한 표로.

읽기: 장부 scores.csv, firm/tunable.yaml, firm/limits.yaml   (바꾸지 않음)
쓰기: docs/research/부서채점판.md, data/research/dept_board.json

표본은 건수가 아니라 신호일 수로 센다 (같은 날 후보끼리는 독립이 아님 — firm/decisions/chart-rules-2026-11-05.md).
신뢰구간 = 신호일별 평균의 평균 ± 1.96 × 표준오차 (신호일 2일 미만이면 없음). 기록용, 판정과 무관.
진행도 기준 = ex_10 확정 신호일 20일 (chart-rules·chart-ai 사전 고정 기준의 N). 그 외 부서는 같은 숫자를 참고로만 씀.

사용법: python scripts/research/dept_board.py [--scores 장부/scores.csv] [--out-md ...] [--out-json ...]
"""
import argparse
import json
import math
from pathlib import Path

import pandas as pd
import yaml
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_params as EP  # noqa: E402  (못 읽으면 실행을 멈춤)

DEPTS = ["earnings-ai", "analyst-desk", "swing-lab", "chart-rules", "chart-ai"]
LABEL = {"earnings-ai": "실적 발표 AI", "analyst-desk": "애널리스트 데스크", "swing-lab": "스크리너",
         "chart-rules": "차트 규칙", "chart-ai": "차트 AI"}
MIN_DAYS = EP.param("research", "dept_board", "min_days")    # 사전 고정 기준의 N (ex_10 확정 신호일) — 값은 비공개 firm/engine_params.yaml `research.dept_board` (사전 등록 원문 그대로)
HORIZONS = [5, 10, 20]


def day_stats(g: pd.DataFrame, h: int) -> dict:
    col = f"ex_{h}"
    d = g.dropna(subset=[col]) if col in g else g.iloc[0:0]
    if d.empty:
        return {"n": 0, "days": 0, "mean": None, "lo": None, "hi": None, "hit": None, "ret": None}
    dm = d.groupby("date")[col].mean()
    m = float(dm.mean())
    lo = hi = None
    if len(dm) >= 2:
        se = float(dm.std(ddof=1)) / math.sqrt(len(dm))
        lo, hi = round(m - 1.96 * se, 2), round(m + 1.96 * se, 2)
    rc = f"ret_{h}"
    return {"n": int(len(d)), "days": int(len(dm)), "mean": round(m, 2), "lo": lo, "hi": hi,
            "hit": round(float((d[col] > 0).mean() * 100), 1),
            "ret": round(float(d[rc].mean()), 2) if rc in d else None}


def build(scores: pd.DataFrame, params: dict, limits: dict) -> list[dict]:
    rows = []
    depts = DEPTS + sorted(set(scores.get("dept", pd.Series(dtype=str)).dropna()) - set(DEPTS))
    for dept in depts:
        g = scores[scores["dept"] == dept] if not scores.empty else scores
        spec = (limits.get("params") or {}).get(f"weight_{dept}") or {}
        row = {"dept": dept, "label": LABEL.get(dept, dept), "cand": int(len(g)),
               "signal_days": int(g["date"].nunique()) if len(g) else 0,
               "first": g["date"].min() if len(g) else None, "last": g["date"].max() if len(g) else None,
               "weight": params.get(f"weight_{dept}"), "weight_max": spec.get("max")}
        for h in HORIZONS:
            row[f"h{h}"] = day_stats(g, h)
        row["progress"] = min(row["h10"]["days"], MIN_DAYS)
        rows.append(row)
    return rows


def fmt_ci(s: dict) -> str:
    if s["days"] == 0:
        return "–"
    ci = f" [{s['lo']:+.2f}, {s['hi']:+.2f}]" if s["lo"] is not None else ""
    return f"{s['mean']:+.2f}{ci}"


def bar(k: int, n: int = MIN_DAYS, width: int = 10) -> str:
    full = round(width * k / n)
    return "█" * full + "░" * (width - full) + f" {k}/{n}"


def render(rows: list[dict], base: str) -> str:
    out = ["# 부서 채점판 (연구용, 기록용 — 판정과 무관)", "",
           f"- 자료: 채점 장부 `scores.csv` ({base}). 만드는 법: `python scripts/research/dept_board.py`",
           "- 표본 단위 = **신호일** (같은 날 후보는 서로 독립이 아님). 괄호 = 95% 신뢰구간 (신호일 평균 ± 1.96×표준오차)",
           f"- 진행도 = 10일 성적이 확정된 신호일 / {MIN_DAYS}일 (차트 규칙·차트 AI 사전 고정 기준의 최소 표본. 다른 부서는 참고)",
           "- 비중 상한(`limits.yaml` max)이 0 이면 성적이 좋아도 주간 회의가 비중을 올릴 수 없다", "",
           "## 1. 한눈에", "",
           "| 부서 | 현재 비중 (상한) | 후보 수 | 신호일 | 진행도 (10일 확정 신호일) |", "|---|---|---|---|---|"]
    for r in rows:
        w = "–" if r["weight"] is None else f"{float(r['weight']) * 100:.0f}%"
        mx = "–" if r["weight_max"] is None else f"{float(r['weight_max']) * 100:.0f}%"
        out.append(f"| {r['label']} | {w} ({mx}) | {r['cand']} | {r['signal_days']} | `{bar(r['progress'])}` |")
    out += ["", "## 2. 기간별 성적 (SPY 대비 초과수익 %p, 신호일 평균)", "",
            "| 부서 | 5일 | 10일 | 20일 | 10일 승률 | 10일 수익률 | 10일 표본 (건/신호일) |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        h10 = r["h10"]
        out.append(f"| {r['label']} | {fmt_ci(r['h5'])} | {fmt_ci(r['h10'])} | {fmt_ci(r['h20'])} | "
                   f"{'–' if h10['hit'] is None else str(h10['hit']) + '%'} | "
                   f"{'–' if h10['ret'] is None else format(h10['ret'], '+.2f') + '%'} | {h10['n']}/{h10['days']} |")
    out += ["", "- '누적' = 위 표 자체 (각 부서 첫 신호일부터 지금까지 전체). '–' = 확정된 표본 0",
            "- 수익률(ret)이 음수인데 초과수익(ex)이 양수면: 시장(SPY)이 더 많이 빠진 기간이라는 뜻", ""]
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scores", default=str(Path("ledger") / "scores.csv"))
    ap.add_argument("--tunable", default="firm/tunable.yaml")
    ap.add_argument("--limits", default="firm/limits.yaml")
    ap.add_argument("--out-md", default="docs/research/부서채점판.md")
    ap.add_argument("--out-json", default="data/research/dept_board.json")
    ap.add_argument("--base", default="실행 시점 main")
    a = ap.parse_args()
    p = Path(a.scores)
    scores = pd.read_csv(p) if p.exists() and p.stat().st_size > 0 else pd.DataFrame(columns=["date", "dept"])
    params = yaml.safe_load(Path(a.tunable).read_text(encoding="utf-8")) or {}
    limits = yaml.safe_load(Path(a.limits).read_text(encoding="utf-8")) or {}
    rows = build(scores, params, limits)
    for path, text in [(a.out_md, render(rows, a.base)),
                       (a.out_json, json.dumps({"min_days": MIN_DAYS, "depts": rows}, ensure_ascii=False, indent=1))]:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")
    print(render(rows, a.base))


if __name__ == "__main__":
    main()
