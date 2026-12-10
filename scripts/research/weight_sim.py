"""부서 비중 공식 되돌려보기 (연구용, 읽기 전용) — 사전 등록 research/prereg/R-012-1.md 그대로.

S0 현재(고정) · A 최소 비중 · B 표본 보정(축소 추정) · C B + 주간 변화폭 상한 ±0.15
미래 자료 금지: 신호일 s 의 ex_10 은 s + 11 영업일부터 사용.
읽기: 장부 scores.csv (읽기만)   쓰기: docs/research/비중공식_시뮬.md, data/research/weight_sim.json
기록용 — 이 결과로 비중·게이트를 바꾸지 않는다.
"""
import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_params as EP  # noqa: E402  (못 읽으면 실행을 멈춤)

DEPTS = ["earnings-ai", "analyst-desk", "swing-lab", "chart-rules", "chart-ai"]
S0 = {"earnings-ai": 0.5, "analyst-desk": 0.5, "swing-lab": 0.0, "chart-rules": 0.0, "chart-ai": 0.0}
A = {"earnings-ai": 0.35, "analyst-desk": 0.35, "swing-lab": 0.10, "chart-rules": 0.10, "chart-ai": 0.10}
K = 20            # 표본 보정 강도 (신호일)
CAP = 0.15        # C: 주간 변화폭 상한
LAG = 11          # 영업일: ex_10 이 알려지는 시점
# 합성 점수 문턱·상위 개수·보유 기간·판단 보류 표본은 비공개 firm/engine_params.yaml `research.weight_sim` (사전 등록 원문 그대로)
MIN_COMPOSITE, TOP_N, H = (EP.param("research", "weight_sim", k) for k in ("min_composite", "top_n", "h"))
MIN_DAYS = EP.param("research", "weight_sim", "min_days")     # 이 미만이면 '표본 부족, 판단 보류'


def norm(w: dict) -> dict:
    s = sum(w.values())
    return {d: w.get(d, 0.0) / s for d in DEPTS} if s > 0 else dict(S0)


def shrink_weights(known: pd.DataFrame) -> dict:
    """B: 부서 점수 = (n·m + k·M)/(n + k). 자료가 없거나 양수 점수가 없으면 S0."""
    col = f"ex_{H}"
    k = known.dropna(subset=[col])
    if k.empty:
        return dict(S0)
    daym = k.groupby(["dept", "date"])[col].mean()
    M = float(daym.mean())
    raw = {}
    for d in DEPTS:
        x = daym[d] if d in daym.index.get_level_values(0) else pd.Series(dtype=float)
        n = len(x)
        m = float(x.mean()) if n else 0.0
        raw[d] = max((n * m + K * M) / (n + K), 0.0)
    return norm(raw) if sum(raw.values()) > 0 else dict(S0)


def cap_weights(new: dict, prev: dict) -> dict:
    clipped = {d: min(max(new[d], prev[d] - CAP), prev[d] + CAP) for d in DEPTS}
    return norm(clipped)


def pick(day: pd.DataFrame, w: dict) -> pd.DataFrame:
    d = day.copy()
    d["norm"] = d.groupby("dept")["score"].rank(pct=True)
    d["contrib"] = d["norm"] * d["dept"].map(lambda x: w.get(x, 0.0))
    g = d.groupby("ticker").agg(comp=("contrib", "sum"), ex=(f"ex_{H}", "first"),
                                ret=(f"ret_{H}", "first"), dept=("dept", "first")).reset_index()
    # 고른 종목의 '주 부서' = 가장 큰 기여를 한 부서 (쏠림 계산용)
    top = d.sort_values("contrib", ascending=False).drop_duplicates("ticker").set_index("ticker")["dept"]
    g["dept"] = g["ticker"].map(top)
    g = g[g["comp"] >= MIN_COMPOSITE]
    return g.sort_values("comp", ascending=False).head(TOP_N)


def simulate(scores: pd.DataFrame) -> dict:
    df = scores.copy()
    df["date"] = pd.to_datetime(df["date"])
    df["known_at"] = df["date"] + pd.offsets.BDay(LAG)
    dates = sorted(df["date"].unique())
    res = {}
    for name in ["S0", "A", "B", "C"]:
        w_prev, week_key, w = dict(S0), None, dict(S0)
        days, hhi, picked_depts, wlog = [], [], [], []
        for t in dates:
            t = pd.Timestamp(t)
            wk = t.isocalendar()[:2]
            if name == "S0":
                w = dict(S0)
            elif name == "A":
                w = dict(A)
            elif wk != week_key:   # B·C: 매주 첫 신호일에 다시 계산
                new = shrink_weights(df[df["known_at"] <= t])
                w = new if name == "B" else cap_weights(new, w_prev)
                w_prev, week_key = w, wk
                wlog.append({"week_start": t.strftime("%Y-%m-%d"), **{d: round(w[d], 3) for d in DEPTS}})
            hhi.append(sum(v * v for v in w.values()))
            pk = pick(df[df["date"] == t], w)
            picked_depts += list(pk["dept"])
            pk = pk.dropna(subset=["ex"])
            if not pk.empty:
                days.append({"date": t.strftime("%Y-%m-%d"), "ex": float(pk["ex"].mean()),
                             "ret": float(pk["ret"].mean()), "hit": float((pk["ex"] > 0).mean()), "n": len(pk)})
        dd = pd.DataFrame(days)
        out = {"days": len(dd), "picks": int(dd["n"].sum()) if len(dd) else 0, "hhi": round(sum(hhi) / len(hhi), 3),
               "weights": wlog}
        if len(dd):
            eq = (1 + dd["ret"] / 100 / H).cumprod()
            out.update(ex=round(dd["ex"].mean(), 2), ret=round(dd["ret"].mean(), 2),
                       hit=round(float((dd["hit"] * dd["n"]).sum() / dd["n"].sum() * 100), 1),
                       mdd=round(float((eq / eq.cummax() - 1).min() * 100), 2))
        vc = pd.Series(picked_depts).value_counts(normalize=True) if picked_depts else pd.Series(dtype=float)
        out["top_dept"] = vc.index[0] if len(vc) else None
        out["top_share"] = round(float(vc.iloc[0]) * 100, 1) if len(vc) else None
        out["dept_share"] = {k: round(float(v) * 100, 1) for k, v in vc.items()}
        res[name] = out
    return res


def render(res: dict, base: str) -> str:
    days = res["S0"]["days"]
    verdict = "**표본 부족, 판단 보류**" if days < MIN_DAYS else "기록용 비교 (채택 판단 아님)"
    L = ["# 부서 비중 공식 되돌려보기 (R-012-1, 기록용)", "",
         f"- 사전 등록: `research/prereg/R-012-1.md` (결과 전 고정). 자료: 채점 장부 `scores.csv` ({base})",
         f"- 10일 성적 확정 신호일: **{days}일** (기준 {MIN_DAYS}일) → {verdict}",
         "- 미래 자료 금지: 신호일 성적은 11영업일 뒤부터 비중 계산에 사용", "",
         "| 공식 | 평균 초과수익 10일 (%p) | 평균 수익률 10일 | 승률 | 대용 최대 낙폭 | 고른 종목 수 (신호일) | 비중 쏠림 HHI | 최다 부서 비율 |",
         "|---|---|---|---|---|---|---|---|"]
    names = {"S0": "S0 현재", "A": "A 최소 비중 10%", "B": "B 표본 보정", "C": "C B + 주간 ±15%p"}
    for k, r in res.items():
        if r["days"] == 0:
            L.append(f"| {names[k]} | – | – | – | – | 0 | {r['hhi']} | – |")
            continue
        L.append(f"| {names[k]} | {r['ex']:+.2f} | {r['ret']:+.2f}% | {r['hit']}% | {r['mdd']:.2f}% | {r['picks']} ({r['days']}) | {r['hhi']} | "
                 f"{r['top_dept']} {r['top_share']}% |")
    L += ["", "- **주의: 비중이 고르게 퍼지면 한 부서만 추천한 종목은 종합 점수가 `min_composite` 0.3 을 못 넘는다** "
          "(예: 비중 0.2 부서 하나 → 최대 0.2). 그래서 B·C 는 '두 부서 이상이 같이 고른 종목' 위주로 고르게 되고 고른 종목 수가 줄어든다. "
          "B·C 의 차이는 '실력 반영'보다 이 문턱 효과일 수 있다",
          "- A 도 같은 이유로 비중 0.10 부서 단독 추천은 문턱(0.3)을 못 넘어 **한 건도 안 뽑힌다**. A 는 사실상 '실적 AI·데스크 비중을 0.35 로 줄인 것'과 같다",
          "- HHI = 비중 제곱합 (1 = 한 부서 몰빵, 0.2 = 5부서 균등). 대용 낙폭은 보유 겹침을 무시한 방향 참고용",
          "", "## 고른 종목의 부서 비율 (%)", ""]
    for k, r in res.items():
        L.append(f"- {names[k]}: " + (", ".join(f"{d} {v}" for d, v in r["dept_share"].items()) or "없음"))
    L += ["", "## B·C 주간 비중 변화", ""]
    for k in ("B", "C"):
        L.append(f"### {names[k]}")
        L.append("| 주 시작 | " + " | ".join(DEPTS) + " |")
        L.append("|---" * (len(DEPTS) + 1) + "|")
        for w in res[k]["weights"]:
            L.append(f"| {w['week_start']} | " + " | ".join(f"{w[d]:.2f}" for d in DEPTS) + " |")
        L.append("")
    L += ["## 과적합·해석 주의", "",
          "- 같은 기간 자료로 공식을 만들고 평가 → 실제보다 좋아 보이는 쪽으로 치우침",
          "- 기간이 짧고(한 번의 하락장 위주) 부서 성적이 장세에 크게 좌우됨. 신호일 수가 적어 차이 대부분이 우연일 수 있음",
          "- B·C 는 미래 자료를 쓰지 않지만, k=20·±0.15 같은 숫자를 다른 값으로 바꿔 다시 돌리면 그 자체가 끼워 맞추기 (금지)"]
    return "\n".join(L) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scores", default=str(Path("ledger") / "scores.csv"))
    ap.add_argument("--out-md", default="docs/research/비중공식_시뮬.md")
    ap.add_argument("--out-json", default="data/research/weight_sim.json")
    ap.add_argument("--base", default="실행 시점 main")
    a = ap.parse_args()
    res = simulate(pd.read_csv(a.scores))
    for path, text in [(a.out_md, render(res, a.base)), (a.out_json, json.dumps(res, ensure_ascii=False, indent=1))]:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")
    print(render(res, a.base))


if __name__ == "__main__":
    main()
