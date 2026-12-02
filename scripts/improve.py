"""주간 개선 회의

1) 실전 검증   : 지난번 변경 후 N주 실전 성적이 이전 설정보다 나쁘면 자동으로 되돌린다.
               검증이 끝날 때까지 새 변경은 하지 않는다 (실험은 한 번에 하나).
2) 조정       : firm/tunable.yaml 값 하나를 1~N칸 움직여 본 후보를 전부 학습 구간에서 채점,
               1등 후보 하나만 검증 구간(최근 N주)에서 시험한다. 둘 다 통과해야 채택.
3) AI 분석    : Claude가 결과를 해석해 일지에 쓰고, 구조 개선 아이디어는 Issue로 올린다.
4) 일지       : 모든 결정(채택·기각·되돌림·보류)을 reports/개선일지.md 에 남긴다.

이 스크립트가 쓰는 파일은 firm/tunable.yaml, firm/history.json, reports/ 뿐이다.
firm/limits.yaml(규칙)과 코드는 읽기만 한다. AI 응답은 숫자 설정에 반영되지 않는다.
"""
import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import yaml

SCORES = Path("ledger/scores.csv")
TUNABLE = Path("firm/tunable.yaml")
LIMITS = Path("firm/limits.yaml")
HISTORY = Path("firm/history.json")
JOURNAL = Path("reports/개선일지.md")
ISSUE = Path("reports/issue_body.md")
PROMPT = Path("prompts/improver.md")


# ---------- 평가 ----------
def evaluate(params: dict, df: pd.DataFrame, horizon: int | None = None) -> dict:
    """설정대로 매일 종목을 골랐다면 평균 초과수익(%p)이 얼마였는지."""
    h = int(horizon or params["holding_days"])
    col = f"ex_{h}"
    if df.empty or col not in df:
        return {"n": 0, "mean": float("nan"), "hit": float("nan")}
    d = df.copy()
    d["norm"] = d.groupby(["date", "dept"])["score"].rank(pct=True)  # 부서별 척도 통일
    d["contrib"] = d["norm"] * d["dept"].map(lambda x: params.get(f"weight_{x}", 0.0))
    g = d.groupby(["date", "ticker"]).agg(comp=("contrib", "sum"), ex=(col, "first")).reset_index()
    g = g[g["comp"] >= params["min_composite"]].dropna(subset=["ex"])
    picks = g.sort_values("comp", ascending=False).groupby("date").head(int(params["top_n"]))
    if picks.empty:
        return {"n": 0, "mean": float("nan"), "hit": float("nan")}
    return {"n": len(picks), "mean": picks["ex"].mean(), "hit": (picks["ex"] > 0).mean() * 100}


def neighbors(params: dict, specs: dict, max_steps: int):
    """값 하나를 위아래로 1~max_steps칸 움직인 후보 (한 번에 하나만 변경)."""
    for k, s in specs.items():
        cur = params[k]
        if "choices" in s:
            ch = s["choices"]
            i = ch.index(cur) if cur in ch else min(range(len(ch)), key=lambda x: abs(ch[x] - cur))
            vals = [ch[j] for j in (i - 1, i + 1) if 0 <= j < len(ch)]
        else:
            step = s["step"]
            vals = [round(cur + d * step, 4) for n in range(1, max_steps + 1) for d in (-n, n)]
            if isinstance(step, int):
                vals = [int(v) for v in vals]
            vals = [v for v in vals if s["min"] <= v <= s["max"]]
        for v in vals:
            if v != cur:
                yield k, v


def fmt(r: dict) -> str:
    if r["n"] == 0:
        return "표본 0"
    return f"{r['mean']:+.2f}%p (승률 {r['hit']:.1f}%, n={r['n']})"


# ---------- AI 분석 ----------
def ask_claude(cfg: dict, context: str) -> dict:
    """공용 llm 모듈 사용 (하루 호출 상한·토큰 기록 공통 적용)."""
    try:
        from llm import call, parse_json
        out = parse_json(call(cfg["model"], PROMPT.read_text(encoding="utf-8"), context,
                              cfg["max_tokens"], "improve", cfg["daily_call_cap"]))
        return {"analysis": str(out.get("analysis", "")), "structural_idea": str(out.get("structural_idea", ""))}
    except Exception as e:
        return {"analysis": f"AI 분석 생략: {type(e).__name__}: {e}", "structural_idea": ""}


# ---------- 본체 ----------
def main() -> None:
    today = date.today()
    params = yaml.safe_load(TUNABLE.read_text(encoding="utf-8"))
    limits = yaml.safe_load(LIMITS.read_text(encoding="utf-8"))
    gates, specs = limits["gates"], limits["params"]
    added = []  # 규칙 파일에 새로 생긴 설정 (예: 새 부서 가중치) → 기본값으로 채움
    for k, sp in specs.items():
        if k not in params:
            params[k] = 0.5 if k.startswith("weight_") else (
                sp["choices"][len(sp["choices"]) // 2] if "choices" in sp else round((sp["min"] + sp["max"]) / 2, 4))
            added.append(f"{k}={params[k]}")
    history = json.loads(HISTORY.read_text(encoding="utf-8")) if HISTORY.exists() else []
    df = pd.read_csv(SCORES) if SCORES.exists() else pd.DataFrame()
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])

    log = [f"## {today} 주간 개선 회의", ""]
    if added:
        log.append(f"- 새 설정 추가(기본값): {', '.join(added)}")
    decision = "변경 없음"
    changed = False

    # 1) 실전 검증 (되돌림)
    last = next((h for h in reversed(history) if h["type"] == "change" and not h.get("reviewed")), None)
    if last and not df.empty:
        since = pd.Timestamp(last["date"])
        post = df[df["date"] >= since]
        cur, prev = evaluate(params, post), evaluate(last["prev_params"], post)
        tag = f"{last['param']} {last['old']}→{last['new']}"
        if (pd.Timestamp(today) - since).days < gates["rollback_after_weeks"] * 7 \
                or cur["n"] < gates["min_picks_holdout"]:
            log.append(f"- 실험 진행 중 ({tag}): 변경 후 확정 표본 {cur['n']}건, 실전 검증 대기")
        else:
            last["reviewed"] = True
            log.append(f"- 실전 검증 ({tag} 이후): 현재 {fmt(cur)} / 이전 {fmt(prev)}")
            if prev["n"] > 0 and prev["mean"] - cur["mean"] > gates["rollback_margin_pct"]:
                params = dict(last["prev_params"])
                history.append({"type": "rollback", "date": str(today), "undo": last["param"],
                                "to": last["old"]})
                decision = f"되돌림: {tag} 이후 실전 성적이 이전 설정보다 나빠 원복"
                changed = True
            else:
                log.append(f"- 실전 검증 통과: {tag} 유지")

    # 2) 조정
    done = df.dropna(subset=["ex_5"]) if not df.empty else df
    pending = next((h for h in reversed(history) if h["type"] == "change" and not h.get("reviewed")), None)
    last_rb = next((h for h in reversed(history) if h["type"] == "rollback"), None)
    in_cooldown = last_rb and (today - date.fromisoformat(last_rb["date"])).days < gates["cooldown_weeks"] * 7
    if changed:
        pass
    elif done.empty:
        decision = "보류: 채점 완료된 후보 없음 (부서 변환기 연결 전)"
    elif pending:
        decision = f"보류: 이전 변경({pending['param']} {pending['old']}→{pending['new']}) 실전 검증 중 — 실험은 한 번에 하나"
    elif in_cooldown:
        decision = f"보류: 되돌림 후 쿨다운 중 ({last_rb['date']})"
    else:
        cutoff = done["date"].max() - timedelta(weeks=gates["holdout_weeks"])
        start = cutoff - timedelta(weeks=gates["train_weeks"])  # 오래된 국면은 학습에서 제외
        train = df[(df["date"] >= start) & (df["date"] < cutoff)]
        hold = df[df["date"] >= cutoff]
        banned = {(h["param"], h["new"]) for h in history if h["type"] == "change" and any(
            r["type"] == "rollback" and r["undo"] == h["param"] and r["date"] > h["date"]
            and (today - date.fromisoformat(r["date"])).days < gates["retry_ban_weeks"] * 7
            for r in history)}
        base_tr = evaluate(params, train)
        log.append(f"- 현재 설정 학습 구간({start:%Y-%m-%d}~{cutoff:%Y-%m-%d}): {fmt(base_tr)}")
        if base_tr["n"] < gates["min_picks_train"]:
            decision = f"보류: 학습 표본 부족 ({base_tr['n']}/{gates['min_picks_train']})"
        else:
            trials = []
            for k, v in neighbors(params, specs, gates["max_steps"]):
                if (k, v) in banned:  # 최근 실전에서 실패해 되돌린 변경은 재시도 금지
                    continue
                cand = {**params, k: v}
                r = evaluate(cand, train)
                if r["n"] >= gates["min_picks_train"]:
                    trials.append((r["mean"] - base_tr["mean"], k, v, cand, r))
            trials.sort(key=lambda t: t[0], reverse=True)
            if not trials or trials[0][0] < gates["min_improve_pct"]:
                best = f"{trials[0][1]}={trials[0][2]} ({trials[0][0]:+.2f}%p)" if trials else "없음"
                decision = f"변경 없음: 기준 이상 개선 후보 없음 (최선 {best})"
            else:
                gain, k, v, cand, r_tr = trials[0]
                base_ho, cand_ho = evaluate(params, hold), evaluate(cand, hold)
                log.append(f"- 1등 후보 {k}: {params[k]} → {v} | 학습 {fmt(r_tr)}")
                log.append(f"- 검증 구간: 현재 {fmt(base_ho)} / 후보 {fmt(cand_ho)}")
                if cand_ho["n"] < gates["min_picks_holdout"]:
                    decision = f"기각: 검증 표본 부족 ({cand_ho['n']}/{gates['min_picks_holdout']})"
                elif base_ho["n"] > 0 and cand_ho["mean"] < base_ho["mean"]:
                    decision = f"기각: {k}={v} 학습에선 좋았지만 검증 구간에서 열위 (과최적화 의심)"
                else:
                    history.append({"type": "change", "date": str(today), "param": k,
                                    "old": params[k], "new": v, "prev_params": dict(params)})
                    params = cand
                    decision = f"채택: {k} {history[-1]['old']} → {v}"
                    changed = True

    # 3) AI 분석
    dept_lines = []
    if not done.empty:
        for dept, g in df.groupby("dept"):
            cells = [f"{h}일 {g[f'ex_{h}'].mean():+.2f}%p(n={g[f'ex_{h}'].notna().sum()})" for h in (5, 10, 20)]
            dept_lines.append(f"- {dept}: " + ", ".join(cells))
    ai = {"analysis": "데이터 없음 — AI 분석 생략", "structural_idea": ""}
    if not done.empty:
        context = "\n".join(["[부서별 평균 초과수익, 전체 후보 기준]", *dept_lines,
                             "", "[이번 주 회의 기록]", *log, f"- 결정: {decision}",
                             "", f"[현재 설정]\n{yaml.safe_dump(params, allow_unicode=True)}"])
        ai = ask_claude(limits["ai"], context)

    # 4) 기록
    if changed or added:
        TUNABLE.write_text("# AI가 스스로 조정하는 값 (주간 개선 회의가 자동으로 바꿈)\n"
                           "# 직접 고쳐도 되지만, 범위는 firm/limits.yaml 안에서만 유효\n"
                           + yaml.safe_dump(params, allow_unicode=True, sort_keys=False), encoding="utf-8")
    HISTORY.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    entry = [*log, f"- **결정: {decision}**"]
    if dept_lines:
        entry += ["", "부서별 성적", *dept_lines]
    entry += ["", f"AI 분석: {ai['analysis']}"]
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    if ai["structural_idea"]:
        entry.append(f"구조 개선 제안 (Issue 등록): {ai['structural_idea']}")
        ISSUE.write_text(f"주간 개선 회의({today})에서 나온 제안입니다.\n\n{ai['structural_idea']}\n\n"
                         f"이번 주 결정: {decision}\n\n코드 변경이 필요하므로 자동 반영하지 않습니다. "
                         f"검토 후 Claude Code로 진행하세요.", encoding="utf-8")
    old = JOURNAL.read_text(encoding="utf-8") if JOURNAL.exists() else "# 개선일지\n\n최신 기록이 위에 옵니다.\n"
    head, _, rest = old.partition("\n\n최신 기록이 위에 옵니다.\n")
    JOURNAL.write_text(f"{head}\n\n최신 기록이 위에 옵니다.\n\n" + "\n".join(entry) + "\n" + rest, encoding="utf-8")
    print(decision)


if __name__ == "__main__":
    main()
