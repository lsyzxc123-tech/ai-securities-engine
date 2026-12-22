"""Time Machine — 집계(summary) · 보고서(md) · 대시보드 카드(HTML 조각) · 주간 텔레그램 요약 줄.

읽기만 한다: predictions.jsonl / scored.jsonl 의 줄 목록을 받아 집계한다. 표본이 모자라면 숫자 대신 None(N/A)을 낸다.
방법: docs/research/타임머신_방법.md 5절.
"""
import html
import hashlib
from statistics import mean, stdev

import numpy as np
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_params as EP  # noqa: E402  (못 읽으면 실행을 멈춤)

MIN_SCORED = 20                 # 채점이 이보다 적으면 Brier·보정표·실제 평균 R 은 N/A
MIN_JUDGE = 50                  # 그룹별 채점 완료가 이보다 적으면 '판단 보류' (방법 5-1절 — 바꾸려면 사용자 승인)
FULL_JUDGE = 100                # (b) 차이가 양수지만 2×SE 미만일 때: 두 그룹 모두 이 건수 전에는 '판단 보류', 이후 '기준 미충족'
N_BOOT, BOOT_SEED = 10_000, 20261113   # 다시 뽑기 횟수·고정 seed
FULL_DAYS = 40  # 판정에 필요한 서로 다른 신호일 수: 50건 규칙과 함께 20일, 100건 규칙과 함께 40일
MIN_DAYS = EP.param("research", "tm_report", "min_days")   # 판단 표본 기준: 비공개 firm/engine_params.yaml `research.tm_report` (사전 등록 원문 그대로)
DAY_BLOCK = 5                   # 다시 뽑기 블록 길이 (연속 신호일). 보유 기간이 겹치는 이웃 날짜를 묶음째 뽑기 위함
MET, NOT_MET, HOLD = "기준 충족", "기준 미충족", "판단 보류"
BINS = [(0.0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.0000001)]
GROUPS = ["승인", "거절", "관망"]
OUTCOMES = ("target", "stop", "neither")


def _avg(xs, nd=4):
    xs = [x for x in xs if x is not None]
    return round(mean(xs), nd) if xs else None


def calibration(scored: list[dict], key: str = "p_target_first", hit: str = "target") -> list[dict]:
    rows = []
    for lo, hi in BINS:
        b = [s for s in scored if s.get(key) is not None and lo <= s[key] < hi]
        rows.append({"bin": f"{lo:.1f}~{min(hi, 1.0):.1f}", "n": len(b), "mean_p": _avg([s[key] for s in b]),
                     "actual": round(sum(s["kind"] == hit for s in b) / len(b), 4) if b else None})
    return rows


def group_baseline(s: list[dict], pool: list[dict]) -> dict:
    """기준선: '같은 그룹의 단순 과거 비율'로 예측했을 때의 Brier 와 비교한다.

    신호마다 기준선 예측 = 그 신호일 전에 보유 기간이 끝난 같은 그룹 신호들의 실제 목표 도달 비율 (그 시점에 알 수 있던 값만).
    그런 과거 신호가 없는 신호는 비교에서 뺀다. 비교 가능한 신호가 20건 미만이면 숫자는 None, 건수만.
    """
    tm, base = [], []
    for x in s:
        prior = [y for y in pool if y.get("group") == x.get("group") and y.get("mature_date") and x.get("signal_date")
                 and y["mature_date"] < x["signal_date"]]
        if not prior:
            continue
        p = sum(y["kind"] == "target" for y in prior) / len(prior)
        hit = float(x["kind"] == "target")
        tm.append((x["p_target_first"] - hit) ** 2)
        base.append((p - hit) ** 2)
    ok = len(tm) >= MIN_SCORED
    b_tm, b_base = (_avg(tm), _avg(base)) if ok else (None, None)
    return {"n": len(tm), "brier_tm": b_tm, "brier_group_rate": b_base,
            "better": (b_tm < b_base) if ok else None, "skill": round(1 - b_tm / b_base, 4) if ok and b_base else None}


def enrich(scored: list[dict], preds: list[dict]) -> list[dict]:
    """채점 줄에 excess_R·drift 0 예측이 없으면(이 기능 전에 적힌 줄) 같은 id 의 예측 줄에서 읽어 채운다. 파일은 고치지 않는다."""
    by_id = {p["id"]: p for p in preds}
    out = []
    for s in scored:
        p = by_id.get(s.get("id"), {})
        d0 = s.get("ev_R_d0", p.get("ev_R_d0"))
        ex = s.get("excess_R")
        if ex is None and s.get("R") is not None and d0 is not None:
            ex = round(s["R"] - d0, 4)
        out.append(s | {"ev_R_d0": d0, "excess_R": ex, "p_target_first_d0": s.get("p_target_first_d0", p.get("p_target_first_d0")),
                        "p_stop_first_d0": s.get("p_stop_first_d0", p.get("p_stop_first_d0"))})
    return out


def multi_brier(p_t: float, p_s: float, kind: str) -> float:
    """다중 분류 Brier: 목표 도달·손절·미도달 세 결과의 (예측 확률 − 실제 1/0)² 합. 0(완벽) ~ 2."""
    probs = {"target": p_t, "stop": p_s, "neither": 1.0 - p_t - p_s}
    return sum((probs[k] - float(kind == k)) ** 2 for k in OUTCOMES)


def _seed(name: str) -> int:
    return int(hashlib.sha256(f"{BOOT_SEED}|{name}".encode()).hexdigest()[:8], 16)


def day_block_index(rng: np.random.Generator, m: int, block: int = DAY_BLOCK, n_boot: int = N_BOOT) -> np.ndarray:
    """신호일 블록 다시 뽑기: 날짜순으로 늘어선 m 개 신호일에서 연속 block 일 묶음을 뽑아 이어 붙여 m 일을 만든다 (n_boot × m 위치 표).
    같은 날 신호는 통째로 같이 뽑히고(날짜 클러스터), 보유 기간이 겹치는 이웃 날짜도 묶음째 같이 뽑힌다."""
    b = min(block, m)
    nb = -(-m // b)
    starts = rng.integers(0, m - b + 1, size=(n_boot, nb))
    return (starts[:, :, None] + np.arange(b)[None, None, :]).reshape(n_boot, nb * b)[:, :m]


def _by_day(days: list[str], values: list[float], order: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """날짜별 (값 합계, 건수) — order 의 날짜 순서대로."""
    pos = {d: k for k, d in enumerate(order)}
    tot, cnt = np.zeros(len(order)), np.zeros(len(order))
    for d, v in zip(days, values):
        tot[pos[d]] += v
        cnt[pos[d]] += 1
    return tot, cnt


def boot_diff(a: list[float], b: list[float], days: list[str], name: str, unit: str = "day") -> dict:
    """같은 신호 묶음의 Brier 차이(a − b) 평균의 95% 구간 (짝지어 다시 뽑기, 고정 seed, 10,000회).

    unit="day"(기본·판정용): 신호일 단위로 묶어, 연속 5 신호일 블록으로 다시 뽑는다. unit="signal": 신호 하나씩 (비교·시험용 — 판정에는 쓰지 않는다).
    구간 전체가 0 아래(상한 < 0)일 때만 'a 가 b 보다 낫다'. 신호일이 블록 2개(10일)도 안 되면 구간을 내지 않는다.
    """
    d = np.asarray(a, dtype=float) - np.asarray(b, dtype=float)
    order = sorted(set(days))
    out = {"diff": round(float(d.mean()), 4), "ci_lo": None, "ci_hi": None, "better": None, "seed": _seed(name), "unit": unit,
           "n": len(d), "n_days": len(order)}
    rng = np.random.default_rng(out["seed"])
    if unit == "signal":
        means = d[rng.integers(0, len(d), size=(N_BOOT, len(d)))].mean(axis=1)
    else:
        if len(order) < 2 * DAY_BLOCK:
            return out
        tot, cnt = _by_day(days, list(d), order)
        idx = day_block_index(rng, len(order))
        means = tot[idx].sum(axis=1) / cnt[idx].sum(axis=1)
    lo, hi = (float(x) for x in np.percentile(means, [2.5, 97.5]))
    return out | {"ci_lo": round(lo, 4), "ci_hi": round(hi, 4), "better": bool(hi < 0)}


def boot_se(groups: dict[str, tuple[list[str], list[float]]], name: str, unit: str = "day") -> dict:
    """그룹 평균(들)과 그 차이의 표준오차를 다시 뽑기로 구한다. groups = {그룹: (신호일 목록, 값 목록)} 1개 또는 2개.

    unit="day": 두 그룹의 신호일을 합친 날짜 줄에서 연속 5일 블록을 같이 뽑는다 (같은 날 시장을 같이 탄 신호·그룹을 한 덩어리로).
    unit="signal": 신호가 서로 독립이라고 보는 보통 표준오차 (비교·시험용). 반환: {"se": {그룹: SE}, "se_diff": 첫째 − 둘째의 SE 또는 None}
    """
    names = list(groups)
    if unit == "signal":
        se = {g: (stdev(v) / len(v) ** 0.5 if len(v) > 1 else None) for g, (_, v) in groups.items()}
        ok = len(names) == 2 and all(se[g] is not None for g in names)
        return {"se": se, "se_diff": (se[names[0]] ** 2 + se[names[1]] ** 2) ** 0.5 if ok else None}
    order = sorted({d for ds, _ in groups.values() for d in ds})
    if len(order) < 2 * DAY_BLOCK:
        return {"se": {g: None for g in names}, "se_diff": None}
    idx = day_block_index(np.random.default_rng(_seed(name)), len(order))
    means = {}
    for g, (ds, vs) in groups.items():
        tot, cnt = _by_day(ds, vs, order)
        with np.errstate(invalid="ignore", divide="ignore"):
            means[g] = tot[idx].sum(axis=1) / cnt[idx].sum(axis=1)     # 그 그룹 신호가 하나도 안 뽑힌 회차는 nan → 빼고 계산
    se = {g: float(np.nanstd(m, ddof=1)) for g, m in means.items()}
    return {"se": se, "se_diff": float(np.nanstd(means[names[0]] - means[names[1]], ddof=1)) if len(names) == 2 else None}


def enough(n: int, n_days: int, full: bool = False) -> bool:
    """판정 최소 표본: 채점 완료 50건 + 서로 다른 신호일 20일. full=True 면 100건 + 40일."""
    return n >= (FULL_JUDGE if full else MIN_JUDGE) and n_days >= (FULL_DAYS if full else MIN_DAYS)


def excess_pair(a: tuple[list[str], list[float]], b: tuple[list[str], list[float]], name: str, unit: str = "day") -> dict:
    """(b) 한 쌍 판정: 평균 excess_R 차이(승인 − 상대)가 2×SE 를 넘으면 충족. 양수지만 못 넘으면 두 그룹 모두 100건+40일 전에는 보류, 이후 미충족.
    차이가 0 이하이면 미충족. SE 는 신호일 블록 다시 뽑기로 구한다 (unit="day")."""
    diff = mean(a[1]) - mean(b[1])
    se = boot_se({"a": a, "b": b}, name, unit)["se_diff"]
    full = enough(len(a[1]), len(set(a[0])), True) and enough(len(b[1]), len(set(b[0])), True)
    if se is None:
        v = HOLD
    elif diff > 2 * se:
        v = MET
    elif diff > 1e-12 and not full:   # 계산 오차 수준의 0 은 양수로 보지 않는다
        v = HOLD
    else:
        v = NOT_MET
    return {"diff": round(diff, 4), "se": None if se is None else round(se, 4), "two_se": None if se is None else round(2 * se, 4), "verdict": v, "unit": unit}


A_KEYS = ("a1_tm_vs_base", "a2_d0_vs_base", "a3_tm_vs_d0")


def evaluate(scored: list[dict]) -> dict:
    """방법 5-1절의 평가. scored = 보유 기간이 지난 채점 줄(enrich 된 것). 결론은 '기준 충족/미충족/판단 보류'만."""
    done = [s for s in scored if s.get("kind") in OUTCOMES and s.get("R") is not None]
    a, ex, xs_by = {}, {}, {}
    for g in GROUPS:
        gs = [s for s in done if s.get("group") == g]
        tm, d0, base, days = [], [], [], []
        for x in gs:   # (a) 같은 신호 묶음: 기준선(그 전까지의 같은 그룹 실제 비율)이 있고 drift 0 예측도 있는 신호
            prior = [y for y in done if y.get("group") == g and y.get("mature_date") and x.get("signal_date") and y["mature_date"] < x["signal_date"]]
            need = (x.get("p_target_first"), x.get("p_stop_first"), x.get("p_target_first_d0"), x.get("p_stop_first_d0"))
            if not prior or any(v is None for v in need):
                continue
            rate = {k: sum(y["kind"] == k for y in prior) / len(prior) for k in OUTCOMES}
            tm.append(multi_brier(need[0], need[1], x["kind"]))
            d0.append(multi_brier(need[2], need[3], x["kind"]))
            base.append(multi_brier(rate["target"], rate["stop"], x["kind"]))
            days.append(x["signal_date"])
        n_days = len(set(days))
        ok, show = enough(len(tm), n_days), len(tm) >= MIN_SCORED
        cmp_ = {"a1_tm_vs_base": boot_diff(tm, base, days, f"{g}|a1"), "a2_d0_vs_base": boot_diff(d0, base, days, f"{g}|a2"),
                "a3_tm_vs_d0": boot_diff(tm, d0, days, f"{g}|a3")} if show else {}
        a[g] = {"n_scored": len(gs), "n_compare": len(tm), "n_days_compare": n_days, "brier_tm": _avg(tm) if show else None,
                "brier_d0": _avg(d0) if show else None, "brier_group_rate": _avg(base) if show else None,
                **{k: {"verdict": HOLD, "diff": None, "ci_lo": None, "ci_hi": None} for k in A_KEYS},
                **{k: c | {"verdict": HOLD if not ok or c["better"] is None else (MET if c["better"] else NOT_MET)} for k, c in cmp_.items()}}
        rows = [s for s in gs if s.get("excess_R") is not None and s.get("signal_date")]
        xs = xs_by[g] = ([s["signal_date"] for s in rows], [s["excess_R"] for s in rows])
        n, nd = len(rows), len(set(xs[0]))
        se = boot_se({g: xs}, f"{g}|se")["se"][g] if n >= MIN_SCORED else None
        ex[g] = {"n": n, "n_days": nd, "avg_excess_R": _avg(xs[1]) if n >= MIN_SCORED else None, "se": None if se is None else round(se, 4),
                 "status": "판단 가능" if enough(n, nd) else HOLD}
    if all(v["status"] != HOLD for v in ex.values()):
        pairs = {"승인−거절": excess_pair(xs_by["승인"], xs_by["거절"], "b|승인−거절"), "승인−관망": excess_pair(xs_by["승인"], xs_by["관망"], "b|승인−관망")}
        vs = [p["verdict"] for p in pairs.values()]
        b = {"verdict": NOT_MET if NOT_MET in vs else HOLD if HOLD in vs else MET, "pairs": pairs}
    else:
        b = {"verdict": HOLD, "pairs": {}}
    return {"min_judge": MIN_JUDGE, "min_days": MIN_DAYS, "full_judge": FULL_JUDGE, "full_days": FULL_DAYS, "n_boot": N_BOOT, "day_block": DAY_BLOCK,
            "unit": "day", "a": a, "excess": ex, "b": b}


def score_block(scored: list[dict], pool: list[dict] | None = None) -> dict:
    """채점 줄 묶음의 Brier·보정표·기준선 비교. 20건 미만이면 숫자는 None, 건수만. pool = 기준선 비율을 만들 채점 줄 전체."""
    s = [x for x in scored if x.get("kind") in OUTCOMES and x.get("p_target_first") is not None]
    pool = [x for x in (scored if pool is None else pool) if x.get("kind") in OUTCOMES]
    enough = len(s) >= MIN_SCORED
    return {"n": len(s), "enough": enough, "baseline": group_baseline(s, pool),
            "brier_target": _avg([x["brier_target"] for x in s]) if enough else None,
            "brier_stop": _avg([x["brier_stop"] for x in s]) if enough else None,
            "brier_multi": _avg([x["brier_multi"] for x in s]) if enough else None,
            # 기준선: 늘 "전체 실제 비율"로 예측했을 때의 Brier (이보다 낮아야 예측이 쓸모 있음)
            "brier_target_base": (lambda p: round(p * (1 - p), 4))(sum(x["kind"] == "target" for x in s) / len(s)) if enough else None,
            "calibration": calibration(s) if enough else None,
            "actual_rate": {k: round(sum(x["kind"] == k for x in s) / len(s), 4) for k in OUTCOMES} if enough else None}


def summarize(preds: list[dict], scored: list[dict], asof: str | None = None, px_last: str | None = None) -> dict:
    """px_last = 받은 시세의 마지막 날짜. 보유 기간이 아직 다 지나지 않은 신호의 채점 줄은 통계에서 뺀다 (n_early 로 건수만).
    일찍 끝난 거래(손절·목표)만 먼저 세면 '미도달'이 빠져 실제 비율이 치우치기 때문이다."""
    all_scored = scored = enrich(scored, preds)
    scored = [s for s in scored if not (px_last and s.get("mature_date") and s["mature_date"] > px_last)]
    ok = [p for p in preds if p.get("p_target_first") is not None]
    groups = {}
    for g in GROUPS:
        gp = [p for p in ok if p["group"] == g]
        gs = [s for s in scored if s.get("group") == g and s.get("kind") in OUTCOMES]
        groups[g] = {"n_signals": sum(p["group"] == g for p in preds), "n_pred": len(gp), "avg_ev_R": _avg([p["ev_R"] for p in gp]),
                     "avg_ev_R_d0": _avg([p.get("ev_R_d0") for p in gp]),
                     "avg_p_target": _avg([p["p_target_first"] for p in gp]), "avg_p_stop": _avg([p["p_stop_first"] for p in gp]),
                     "n_scored": len(gs), "avg_R_actual": _avg([s["R"] for s in gs]) if len(gs) >= MIN_SCORED else None}
    hist = [p for p in preds if p.get("hist_n") is not None]
    return {"asof": asof, "n_signals": len(preds), "n_pred": len(ok), "n_mc_na": len(preds) - len(ok),
            "n_hist": len(hist), "n_hist_low": sum(bool(p.get("low_sample")) for p in hist),
            "n_earn": sum(p.get("earnings_in_horizon") is True for p in preds),
            "n_backfill": sum(p.get("mode") == "backfill" for p in preds), "n_daily": sum(p.get("mode") == "daily" for p in preds),
            "groups": groups, "score_all": score_block(scored), "score_daily": score_block([s for s in scored if s.get("mode") == "daily"], scored),
            "n_no_entry": sum(s.get("kind") == "no_entry" for s in scored), "n_early": len(all_scored) - len(scored), "px_last": px_last,
            "min_scored": MIN_SCORED, "eval": evaluate(scored)}


def _f(v, nd=2, sign=False, pct=False):
    if v is None:
        return "N/A"
    return f"{v * 100:.0f}%" if pct else (f"{v:+.{nd}f}" if sign else f"{v:.{nd}f}")


def markdown(summary: dict, preds: list[dict], scored: list[dict], run: dict) -> str:
    s, a = summary, summary["score_all"]
    L = ["# Time Machine 현황 (자동 생성 — 기록용, 게이트 판정과 무관)", "",
         f"- 기준: {s['asof'] or 'N/A'} · 예측 {s['n_signals']}건 (확률 계산 {s['n_pred']}건, N/A {s['n_mc_na']}건) · 채점 {a['n']}건",
         f"- 그날 계산(daily) {s['n_daily']}건 · 과거 재계산(backfill) {s['n_backfill']}건 · 보유 구간에 실적 {s['n_earn']}건 · 과거 셋업 재실행 {s['n_hist']}건 (표본 부족 {s['n_hist_low']}건)",
         f"- 방법: docs/research/타임머신_방법.md · 마지막 실행: {run.get('run_utc', '')} ({run.get('seconds', '')}초)", ""]
    if run.get("blocked"):
        L += [f"> 멈춤·경고: {run['blocked']}", ""]
    L += ["## 그룹별 (예측 평균 vs 실제)", "", "| 그룹 | 신호 | 평균 ev_R(예측) | 평균 ev_R(drift 0) | 평균 목표 확률 | 평균 손절 확률 | 채점 | 실제 평균 R |", "|---|---|---|---|---|---|---|---|"]
    for g, v in s["groups"].items():
        L.append(f"| {g} | {v['n_signals']} | {_f(v['avg_ev_R'], sign=True)} | {_f(v.get('avg_ev_R_d0'), sign=True)} | {_f(v['avg_p_target'], pct=True)} | {_f(v['avg_p_stop'], pct=True)} | {v['n_scored']} | {_f(v['avg_R_actual'], sign=True)} |")
    L += ["", f"## 보정 (예측 확률이 실제와 맞았나) — 채점 {a['n']}건", "",
          f"보유 기간이 다 지난 신호만 센다. 일찍 끝났지만 보유 기간이 아직 안 지난 신호 {s.get('n_early', 0)}건은 기다리는 중 (먼저 세면 손절 쪽으로 치우침).", ""]
    b = a["baseline"]
    verdict = "N/A (표본 부족)" if b["better"] is None else ("Time Machine 이 기준선보다 낫다" if b["better"] else "Time Machine 이 기준선보다 낫지 않다")
    L += [f"- 기준선 비교 (같은 그룹의 과거 실제 비율로 예측했을 때): 비교 가능 {b['n']}건 · Time Machine Brier {_f(b['brier_tm'], 4)} vs 기준선 {_f(b['brier_group_rate'], 4)} → **{verdict}**", ""]
    if not a["enough"]:
        L += [f"표본 부족: 채점 {a['n']}건 < {s['min_scored']}건 → Brier·보정표는 N/A (끼워 맞추지 않음).", ""]
    else:
        L += [f"- Brier(목표 도달) {_f(a['brier_target'], 4)} (전체 실제 비율을 사후에 알고 쓴 참고선 {_f(a['brier_target_base'], 4)}) · Brier(손절) {_f(a['brier_stop'], 4)} · 다중 {_f(a['brier_multi'], 4)}",
              f"- 그날 계산(daily) 줄만: 채점 {s['score_daily']['n']}건, Brier(목표) {_f(s['score_daily']['brier_target'], 4)}", "",
              "| 예측 목표 확률 구간 | 건수 | 평균 예측 | 실제 도달 비율 |", "|---|---|---|---|"]
        L += [f"| {c['bin']} | {c['n']} | {_f(c['mean_p'], pct=True)} | {_f(c['actual'], pct=True)} |" for c in a["calibration"]]
        L.append("")
    ev = s["eval"]
    L += [f"## 평가 (방법 5-1절 — 그룹별 채점 완료 {ev['min_judge']}건 + 신호일 {ev['min_days']}일 미만은 '판단 보류')", "",
          "| 그룹 | 채점 완료(신호 수) | 신호일 수 | 평균 excess_R (실제 R − drift 0 기대값) | 표준오차(날짜 블록) | 상태 |", "|---|---|---|---|---|---|"]
    L += [f"| {g} | {v['n']} | {v['n_days']} | {_f(v['avg_excess_R'], sign=True)} | {_f(v['se'])} | {v['status']} |" for g, v in ev["excess"].items()]
    pr = " · ".join(f"{k} {_f(v['diff'], sign=True)} (2×SE {_f(v['two_se'])}) → {v['verdict']}" for k, v in ev["b"]["pairs"].items())
    L += ["", f"- (b) 평균 excess_R: 승인−거절, 승인−관망 차이가 각각 2×SE 를 넘는가: **{ev['b']['verdict']}**" + (f" ({pr})" if pr else ""), "",
          "| 그룹 | 비교 가능(신호 수) | 신호일 수 | 다중 Brier: drift 포함 | drift 0 | 기준선 | (a-1) drift 포함 < 기준선 | (a-2) drift 0 < 기준선 | (a') drift 포함 < drift 0 |", "|---|---|---|---|---|---|---|---|---|"]
    cell = lambda c: c["verdict"] + ("" if c.get("ci_lo") is None else f" (차이 {_f(c['diff'], 4, sign=True)}, 95% 구간 {_f(c['ci_lo'], 4, sign=True)} ~ {_f(c['ci_hi'], 4, sign=True)})")   # noqa: E731
    L += [f"| {g} | {v['n_compare']} | {v['n_days_compare']} | {_f(v['brier_tm'], 4)} | {_f(v['brier_d0'], 4)} | {_f(v['brier_group_rate'], 4)} | {cell(v['a1_tm_vs_base'])} | {cell(v['a2_d0_vs_base'])} | {cell(v['a3_tm_vs_d0'])} |"
          for g, v in ev["a"].items()]
    L += ["", f"Brier 는 목표 도달·손절·미도달 세 결과의 다중 분류 Brier. 구간·표준오차는 **신호일 단위**로 묶어 연속 {ev['day_block']} 신호일 블록을 {ev['n_boot']:,}회 다시 뽑아 구한다"
          " (같은 날 신호는 같이 움직이고, 보유 기간이 겹치는 이웃 날짜도 서로 독립이 아니기 때문).",
          f"95% 구간이 전부 0 아래일 때만 '기준 충족'. 숫자는 20건부터 참고로 적고, 결론 문구는 {ev['min_judge']}건 + {ev['min_days']}일부터 쓴다. 기록용이며 게이트 판정과 무관하다.", ""]
    L += ["## 최근 예측 20건", "", "| 신호일 | 종목 | 그룹 | 목표 먼저 | 손절 먼저 | 미도달 | ev_R | ev_R(drift 0) | MAE 중앙 | MFE 중앙 | 실적 | 과거 셋업 (n·승·패·평균R) | 비고 |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for p in sorted(preds, key=lambda x: (x["signal_date"], x["ticker"]), reverse=True)[:20]:
        h = "N/A" if p.get("hist_n") is None else f"{p['hist_n']}·{p['hist_win']}·{p['hist_loss']}·{_f(p['avg_R_hist'], sign=True)}{' (표본 부족)' if p.get('low_sample') else ''}"
        e = {True: "있음", False: "없음", None: "N/A"}[p.get("earnings_in_horizon")]
        L.append(f"| {p['signal_date']} | {p['ticker']} | {p['group']} | {_f(p['p_target_first'], pct=True)} | {_f(p['p_stop_first'], pct=True)} | {_f(p['p_neither'], pct=True)} | "
                 f"{_f(p['ev_R'], sign=True)} | {_f(p.get('ev_R_d0'), sign=True)} | {_f(p['median_MAE_R'], sign=True)} | {_f(p['median_MFE_R'], sign=True)} | {e} | {h} | {p.get('mc_note') or ''} |")
    L += ["", "## 최근 채점 20건", ""]
    if not scored:
        L.append("아직 채점된 거래가 없습니다.")
    else:
        ko = {"target": "목표 도달", "stop": "손절", "neither": "미도달", "no_entry": "진입 안 함"}
        L += ["| 신호 | 그룹 | 예측 목표 확률 | 실제 | R | excess_R | 청산일 | 출처 | 가상 결과와 같음 |", "|---|---|---|---|---|---|---|---|---|"]
        for x in enrich(scored, preds)[-20:][::-1]:
            L.append(f"| {x['id']} | {x['group']} | {_f(x.get('p_target_first'), pct=True)} | {ko.get(x['kind'], x['kind'])} | {_f(x.get('R'), sign=True)} | {_f(x.get('excess_R'), sign=True)} | {x.get('exit_date') or ''} | {x.get('src')} | "
                     f"{ {True: '예', False: '아니오', None: 'N/A'}[x.get('virt_match')] } |")
    L += ["", "## 읽을 때 주의", "- 최근 250일의 움직임이 되풀이된다고 가정한 확률이다. 추세·뉴스는 모른다 — 그래서 채점으로 확인한다",
          "- 과거 재계산(backfill) 줄은 그날 실제로 돌린 예측이 아니다",
          "- ev_R(drift 0) 은 최근 250일의 평균 오르내림을 뺀 값이다. ev_R 과 차이가 크면 그 기대값은 '최근 추세가 이어진다'는 가정에서 나온 것이다", "- AI 판단 부서의 신호는 과거 셋업 재실행이 N/A 다 (규칙으로 재현 불가)"]
    return "\n".join(L) + "\n"


# ───────── 대시보드 카드 (HTML 조각. 대시보드와 같은 색 변수를 쓴다. 외부 스크립트 없음) ─────────
CARD_CSS = """
.tm{background:var(--panel,#131a2a);border:1px solid var(--line,#232d46);border-radius:14px;padding:18px 18px 14px;color:var(--text,#e7ebf5)}
.tm h2{font-size:16px;margin:0 0 4px;font-weight:700}.tm h2 small{color:var(--muted,#8c96ae);font-weight:400;font-size:12.5px;margin-left:6px}
.tm .sub{color:var(--muted,#8c96ae);font-size:13px;margin:0 0 12px}
.tm .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:18px;align-items:start}
.tm h3{font-size:13px;color:var(--muted,#8c96ae);font-weight:600;margin:0 0 6px}
.tm svg{width:100%;height:auto;display:block}
.tm svg text{fill:var(--muted,#8c96ae);font-size:11px;font-variant-numeric:tabular-nums}
.tm svg .val{fill:var(--text,#e7ebf5);font-size:12px}
.tm .empty{color:var(--muted,#8c96ae);font-size:13px;border:1px dashed var(--line,#232d46);border-radius:10px;padding:18px 12px;text-align:center}
.tm .scroll{overflow-x:auto}.tm table{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
.tm th,.tm td{padding:5px 8px;text-align:right;border-bottom:1px solid var(--line,#232d46);white-space:nowrap}
.tm th:first-child,.tm td:first-child{text-align:left;position:sticky;left:0;background:var(--panel,#131a2a)}
.tm th{color:var(--muted,#8c96ae);font-weight:500}.tm .note{color:var(--faint,#5f6985);font-size:12px;margin:10px 0 0}
"""


def _calib_svg(cal: list[dict]) -> str:
    """보정 그래프: 가로 = 예측 목표 확률, 세로 = 실제 도달 비율. 점이 대각선에 가까울수록 잘 맞은 것. 점 크기는 같고 건수는 글자로."""
    w, h, m = 300, 236, 40
    x = lambda p: m + p * (w - m - 22)         # noqa: E731
    y = lambda p: h - 48 - p * (h - 48 - 24)   # noqa: E731
    g = [f'<line x1="{x(0)}" y1="{y(t):.1f}" x2="{x(1)}" y2="{y(t):.1f}" stroke="var(--line,#232d46)" stroke-width="1"/>'
         f'<text x="{x(0) - 6}" y="{y(t) + 4:.1f}" text-anchor="end">{int(t * 100)}%</text>'
         f'<text x="{x(t):.1f}" y="{h - 30}" text-anchor="middle">{int(t * 100)}%</text>' for t in (0, 0.5, 1)]
    g.append(f'<line x1="{x(0)}" y1="{y(0):.1f}" x2="{x(1)}" y2="{y(1):.1f}" stroke="var(--muted,#8c96ae)" stroke-width="1" stroke-dasharray="4 4"/>')
    pts = [c for c in cal if c["n"] and c["actual"] is not None]
    if len(pts) > 1:
        g.append('<polyline fill="none" stroke="var(--accent,#88aaff)" stroke-width="2" points="'
                 + " ".join(f"{x(c['mean_p']):.1f},{y(c['actual']):.1f}" for c in pts) + '"/>')
    for c in pts:
        tip = f"예측 {c['mean_p'] * 100:.0f}% → 실제 {c['actual'] * 100:.0f}% ({c['n']}건)"
        g.append(f'<g><title>{tip}</title><circle cx="{x(c["mean_p"]):.1f}" cy="{y(c["actual"]):.1f}" r="12" fill="transparent"/>'
                 f'<circle cx="{x(c["mean_p"]):.1f}" cy="{y(c["actual"]):.1f}" r="5" fill="var(--accent,#88aaff)" stroke="var(--panel,#131a2a)" stroke-width="2"/>'
                 f'<text class="val" x="{x(c["mean_p"]):.1f}" y="{y(c["actual"]) - 10:.1f}" text-anchor="middle">{c["n"]}건</text></g>')
    return (f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="보정 그래프: 예측 목표 확률 대 실제 도달 비율">{"".join(g)}'
            f'<text x="{x(0.5):.1f}" y="{h - 8}" text-anchor="middle">예측 목표 확률 →</text>'
            f'<text x="{x(0)}" y="12">실제 도달 비율 ↑</text></svg>')


def _ev_svg(groups: dict) -> str:
    """그룹별 평균 ev_R 가로 막대 (0 기준 좌우). 값은 막대 옆 글자로."""
    rows = [(g, v["avg_ev_R"], v["n_pred"]) for g, v in groups.items()]
    vals = [abs(v) for _, v, _ in rows if v is not None]
    mx = max(vals + [0.05])
    w, rh, left, right = 300, 34, 78, 58
    zero, half = left + (w - left - right) / 2, (w - left - right) / 2
    g = [f'<line x1="{zero}" y1="2" x2="{zero}" y2="{rh * len(rows)}" stroke="var(--muted,#8c96ae)" stroke-width="1"/>']
    for i, (name, v, n) in enumerate(rows):
        cy = i * rh + rh / 2
        g.append(f'<text x="0" y="{cy + 4}">{html.escape(name)} {n}건</text>')
        if v is None:
            g.append(f'<text class="val" x="{w}" y="{cy + 4}" text-anchor="end">N/A</text>')
            continue
        bw = max(abs(v) / mx * half, 1.5)
        bx = zero if v >= 0 else zero - bw
        g.append(f'<g><title>{html.escape(name)}: 평균 ev_R {v:+.2f} ({n}건)</title><rect x="{bx:.1f}" y="{cy - 8}" width="{bw:.1f}" height="16" rx="4" fill="var(--accent,#88aaff)"/>'
                 f'<text class="val" x="{w}" y="{cy + 4}" text-anchor="end">{v:+.2f}R</text></g>')   # 값은 늘 오른쪽 끝 칸 (막대·이름과 안 겹치게)
    return f'<svg viewBox="0 0 {w} {rh * len(rows) + 4}" role="img" aria-label="그룹별 평균 ev_R">{"".join(g)}</svg>'


def card_html(s: dict) -> str:
    """대시보드에 넣을 'Time Machine' 카드 조각. 표본이 모자라면 그래프 대신 안내문을 보여 준다."""
    a = s["score_all"]
    if a["enough"]:
        b = a["baseline"]
        vs = "비교 표본 부족 (N/A)" if b["better"] is None else (f'Brier {_f(b["brier_tm"], 3)} vs 그룹 과거 비율 기준선 {_f(b["brier_group_rate"], 3)} → '
                                                                 + ("기준선보다 나음" if b["better"] else "기준선보다 낫지 않음"))
        calib = _calib_svg(a["calibration"]) + f'<p class="note">{vs} (낮을수록 좋음) · 채점 {a["n"]}건. 점선 = 완벽한 예측</p>'
    else:
        calib = f'<div class="empty">채점 {a["n"]}건 / 필요 {s["min_scored"]}건<br>표본이 모이면 보정 그래프가 표시됩니다 (지금은 N/A)</div>'
    rows = "".join(f'<tr><td>{g}</td><td>{v["n_signals"]}</td><td>{_f(v["avg_ev_R"], sign=True)}</td><td>{_f(v["avg_p_target"], pct=True)}</td>'
                   f'<td>{_f(v["avg_p_stop"], pct=True)}</td><td>{v["n_scored"]}</td><td>{_f(v["avg_R_actual"], sign=True)}</td></tr>' for g, v in s["groups"].items())
    return (f'<section class="tm"><h2>Time Machine <small>신호별 예측 확률과 사후 채점 · 기록용 (게이트 판정과 무관)</small></h2>'
            f'<p class="sub">기준 {html.escape(str(s["asof"] or "N/A"))} · 예측 {s["n_signals"]}건 · 채점 {a["n"]}건 (보유 기간 대기 {s.get("n_early", 0)}건) · 과거 재계산 {s["n_backfill"]}건 포함</p>'
            f'<div class="grid"><div><h3>예측 vs 실제 (목표가에 먼저 닿을 확률)</h3>{calib}</div>'
            f'<div><h3>그룹별 평균 기대값 (ev_R, 예측)</h3>{_ev_svg(s["groups"])}</div></div>'
            f'<div class="scroll"><table><thead><tr><th>그룹</th><th>신호</th><th>평균 ev_R</th><th>목표 확률</th><th>손절 확률</th><th>채점</th><th>실제 평균 R</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>'
            f'<p class="note">최근 250일 일봉을 1만 번 다시 섞어 본 확률입니다. 실제 평균 R·보정은 채점 {s["min_scored"]}건 이상일 때만 표시합니다.</p></section>')


def card_page(s: dict) -> str:
    """카드 미리보기 한 장 (대시보드에 붙이기 전 확인용)."""
    return ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Time Machine 카드 미리보기</title><style>:root{--bg:#0c111d;--panel:#131a2a;--line:#232d46;--text:#e7ebf5;--muted:#8c96ae;--faint:#5f6985;--accent:#88aaff;color-scheme:dark}'
            'body{margin:0;background:var(--bg);font-family:-apple-system,"Apple SD Gothic Neo","Malgun Gothic","Noto Sans CJK KR",system-ui,sans-serif;font-size:15px;line-height:1.55}'
            f'.wrap{{max-width:1180px;margin:0 auto;padding:20px}}{CARD_CSS}</style></head><body><div class="wrap">{card_html(s)}</div></body></html>\n')


def weekly_lines(s: dict) -> list[str]:
    """금요일 텔레그램 주간 요약에 붙일 줄 (주 1회 요약만 — 매일 알림 없음)."""
    a = s["score_all"]
    ev = " · ".join(f"{g} {_f(v['avg_ev_R'], sign=True)}R({v['n_pred']})" for g, v in s["groups"].items())
    L = ["⏳ Time Machine (기록용)", f"예측 {s['n_signals']}건 · 채점 {a['n']}건 (보유 기간 대기 {s.get('n_early', 0)}건)", f"평균 ev_R(예측): {ev}"]
    L.append("excess_R(실제−drift0): " + " · ".join(f"{g} {_f(v['avg_excess_R'], sign=True)}({v['n']}건/{v['n_days']}일)" for g, v in s["eval"]["excess"].items())
             + f" → {s['eval']['b']['verdict']}")
    b = a["baseline"]
    L.append(f"보정: 표본 부족 (채점 {a['n']}/{s['min_scored']}) → N/A" if b["better"] is None
             else f"Brier {_f(b['brier_tm'], 3)} vs 기준선 {_f(b['brier_group_rate'], 3)} → {'기준선보다 나음' if b['better'] else '기준선보다 낫지 않음'}")
    return L
