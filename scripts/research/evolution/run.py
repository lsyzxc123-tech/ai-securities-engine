"""진화 엔진 연구용 1판 실행 — 리그 테이블·도태 판정·분열 감지·변이 후보·과최적화 경고·앙상블 그림자 장부.

사용법 (저장소 맨 위에서):
  python scripts/research/evolution/run.py            # 계산하고 아래 파일에 저장
  python scripts/research/evolution/run.py --dry-run  # 화면에만 요약 (저장 안 함)
쓰는 곳 (새 파일만): data/research/evolution/, docs/research/진화엔진_리그.md, docs/research/진화일지_엔진.md
AI 호출 없음 (비용 $0). 등록부·장부·일일 업무는 읽기만 한다. 기준: docs/research/진화엔진_기준.md
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine as E  # noqa: E402

OUT_DIR = Path("data/research/evolution")
LEAGUE_MD = Path("docs/research/진화엔진_리그.md")
JOURNAL = Path("docs/research/진화일지_엔진.md")


def f(x, fmt="+.2f", na="–"):
    return na if x is None or (isinstance(x, float) and math.isnan(x)) else format(x, fmt)


def pct(x):
    return f(x * 100 if x == x else x, ".0f") + ("%" if x == x else "")


def make_mutants(root: Path, rows: list[dict], today: str, write: bool) -> tuple[list[dict], list[str], str]:
    """기준 6절: 부모 1명에게 M1~M4 를 하나씩. 이미 만든 (부모, 코드)는 다시 만들지 않는다."""
    idx_path = root / OUT_DIR / "mutants/index.json"
    index = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.exists() else []
    parent = E.pick_parent(rows)
    if parent is None:
        return index, [], f"변이 보류: 채점 완료 {E.PARENT_MIN_N}건 이상인 애널리스트 없음 " \
                          f"(최다 {max((r['n'] for r in rows), default=0)}건)"
    src = root / "agents" / f"{parent['dept']}.md"
    if not src.exists():
        return index, [], f"변이 보류: 부모 지침 파일 없음 ({src.relative_to(root)})"
    prompt = src.read_text(encoding="utf-8")
    done = {(m["parent"], m["code"]) for m in index}
    new, journal = [], []
    for code, (elem, why) in E.MUTATIONS.items():
        if (parent["dept"], code) in done:
            continue
        res = E.mutate_text(prompt, code)
        if res is None:
            journal.append(f"- {today} | {parent['dept']} {code}({elem}) 건너뜀 — 지침에 바꿀 부분 없음")
            continue
        text, change = res
        mid = f"{parent['dept']}-{code.lower()}"
        if write:
            p = root / OUT_DIR / "mutants" / f"{mid}.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        new.append({"id": mid, "parent": parent["dept"], "code": code, "element": elem, "created": today,
                    "change": change, "why": why, "status": "섀도 대기 (실행 전, 비중 0)",
                    "parent_at_creation": {"n": parent["n"], "mean_R": parent["mean_R"]}})
        journal.append(f"- {today} | {mid} | 바꾼 것: {change} | 왜: {why} "
                       f"(부모 {parent['dept']} 평균 {f(parent['mean_R'])}R, n={parent['n']})")
    index += new
    if write and new:
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        idx_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return index, journal, f"변이: 부모 {parent['dept']} → 새 후보 {len(new)}개"


def overfit_rows(root: Path, picks: pd.DataFrame, index: list[dict]) -> list[dict]:
    """후보별 과최적화 점검. 후보 섀도 추천(data/research/evolution/shadow_picks/*.csv)이 아직 없으면 '섀도 실행 전'."""
    sp = sorted((root / OUT_DIR / "shadow_picks").glob("*.csv"))
    shadow = pd.concat([pd.read_csv(p) for p in sp], ignore_index=True) if sp else pd.DataFrame(columns=["dept"])
    out = []
    for m in index:
        par = picks[picks["dept"] == m["parent"]]
        base = E.summarize(par[par["date"] < m["created"]])
        par_after = E.summarize(par[par["date"] >= m["created"]])
        mine = shadow[shadow["dept"] == m["id"]]
        if mine.empty:
            flag = "섀도 실행 전 (채점 없음)"
        else:
            mine = mine.merge(picks[["date", "ticker", "ex", "ret", "atr_pct"]].drop_duplicates(["date", "ticker"]),
                              on=["date", "ticker"], how="left")
            mine["ex_net"] = mine["ex"] - E.COST
            mine["R"] = mine["ex_net"] / (E.stop_atr() * mine["atr_pct"])
            mine["hit"] = (mine["ex_net"] > 0).astype(float).where(mine["ex"].notna())
            flag = E.overfit_flag(base, E.summarize(mine), par_after)
        out.append({"id": m["id"], "base_R": base["mean_R"], "base_n": base["n"], "flag": flag})
    return out


def render(rows, fis, near, muts, mut_msg, overfit, ens, base_calls, cap, today, commit) -> str:
    L = [f"# 진화 엔진 리그 테이블 (연구용, 자동 생성 {today})", "",
         f"> 기준: docs/research/진화엔진_기준.md (결과 전 고정). 기준 커밋 `{commit}`. 공식 채점(10거래일, SPY 대비, 비용 0.20%p 반영)만 씀.",
         "> **기록용**. 등록부·비중·일일 업무에 반영하지 않는다. 반영은 11/25 뒤 4단계 PR.", "",
         "## 1. 리그 (애널리스트별)", "",
         "| 애널리스트 | 판정 | 채점 n (대기) | 신호일 | excess_R 평균 [95%] | 적중률 | 관망 적중 (n) | 판단 적중 | 선별력 %p | Brier (전체) | MDD vs SPY |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: -(r["mean_R"] if r["mean_R"] == r["mean_R"] else -9)):
        L.append(f"| {r['dept']} | **{r['verdict']}** | {r['n']} ({r['pending']}) | {r['m']} | "
                 f"{f(r['mean_R'])} [{f(r['ci_lo'])}, {f(r['ci_hi'])}] | {pct(r['hit'])} | "
                 f"{pct(r['watch_hit'])} ({r['watch_n']}) | {pct(r['decision_hit'])} | {f(r['select'])} | "
                 f"{f(r['brier'], '.3f')} ({f(r['brier_all'], '.3f')}) | {f(r['mdd'], '.1f')}% / {f(r['spy_mdd'], '.1f')}% |")
    L += ["", "판정 사유: " + " · ".join(f"{r['dept']} — {r['why']}" for r in rows), "",
          "## 2. 국면별 (게이트의 SPY 200일선 판정)", "",
          "| 애널리스트 | 위: n·일 | 위: excess_R [95%] | 아래: n·일 | 아래: excess_R [95%] |", "|---|---|---|---|---|"]
    for r in rows:
        u, d = r["regimes"][E.REG_UP], r["regimes"][E.REG_DOWN]
        L.append(f"| {r['dept']} | {u['n']}·{u['m']} | {f(u['mean_R'])} [{f(u['ci_lo'])}, {f(u['ci_hi'])}] | "
                 f"{d['n']}·{d['m']} | {f(d['mean_R'])} [{f(d['ci_lo'])}, {f(d['ci_hi'])}] |")
    L += [f"", f"국면 표본 기준 {E.N_REG}건·{E.M_REG}일. 아래 국면은 11-20 부터라 채점 완료 기록이 아직 거의 없다 → 국면 구분 없는 도태 금지(기준 5절 ②).", "",
          "## 3. 분열 감지 (신규 전문 애널리스트 후보 — 제안만)", ""]
    L += [f"- **후보**: {x['dept']} × {x['kind']} '{x['key']}' — {f(x['mean_R'])}R [{f(x['ci_lo'])}, {f(x['ci_hi'])}], n={x['n']}·{x['m']}일"
          for x in fis] or [f"- 후보 없음 (칸 기준 {E.N_CELL}건·{E.M_CELL}일 + 구간 하한 > 0)."]
    if near:
        L.append("- 관찰용(표본 미달, 판정 아님) 평균 상위 칸: " +
                 " · ".join(f"{x['dept']}×{x['key']} {f(x['mean_R'])}R (n={x['n']})" for x in near))
    L += ["", "## 4. 변이 후보 (섀도 전용, 실제 비중 0)", "", f"- {mut_msg}",
          f"- 비용 상한: 기존 애널리스트 호출 하루 중앙값 {base_calls:g}회 × 20% → 섀도 추가 호출 **주 {cap}회 이하**. 1판은 호출 0회 (실행은 4단계 PR)."]
    if muts:
        L += ["", "| 후보 | 바꾼 것 (1개) | 왜 | 상태 | 과최적화 점검 |", "|---|---|---|---|---|"]
        ov = {o["id"]: o for o in overfit}
        for m in muts:
            L.append(f"| {m['id']} | {m['change']} | {m['why']} | {m['status']} | {ov.get(m['id'], {}).get('flag', '–')} |")
    L += ["", "## 5. 앙상블 그림자 장부 (현금 한도: 매수 금액 ≤ 현금, 수량 축소)", "",
          "| 장부 | 판정 | 청산 건 (보유) | 총수익 % | 건당 순수익 %p | 건당 SPY 대비 %p | 적중률 | 수량 축소 | 최저 현금 $ |",
          "|---|---|---|---|---|---|---|---|---|"]
    for k, v in ens.items():
        spy = k.startswith("SPY")
        L.append(f"| {k} | {v['verdict']} | {v['trades']} ({v['open']}) | {f(v['ret_pct'])} | {f(v['mean_net'])} | "
                 f"{'–' if spy else f(v['mean_ex_net'])} | {'–' if spy else pct(v['hit'])} | {v['shrunk']} | {v['cash_min']:,.0f} |")
    L += ["", "- 열린 포지션은 원가로 평가 (일별 가격 없음). 현금은 음수가 되지 않는다 (시험으로 확인).",
          "- 체결은 공식 채점과 같은 가정(다음 날 시가 → 10거래일째 종가). 게이트 거절·손절은 반영하지 않은 '선택 자체'의 비교다.", ""]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--root", default=".")
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    today = str(date.today())
    write = not a.dry_run

    data = E.load(root)
    picks, watch = E.build_records(data)
    rows = E.league(picks, watch)
    overall = {r["dept"]: r["mean_R"] for r in rows}
    fis, near = E.fission(picks, overall), E.fission_near(picks)
    index, journal, mut_msg = make_mutants(root, rows, today, write)
    overfit = overfit_rows(root, picks, index)
    ens = E.ensemble(picks, data["scores"])
    base_calls = E.baseline_calls(data["usage"])
    cap = E.weekly_call_cap(base_calls)
    try:
        import subprocess
        commit = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                                capture_output=True, text=True).stdout.strip() or "?"
    except Exception:
        commit = "?"
    md = render(rows, fis, near, index, mut_msg, overfit, ens, base_calls, cap, today, commit)

    for r in rows:
        print(f"{r['dept']}: {r['verdict']} — n={r['n']}, 평균 {f(r['mean_R'])}R [{f(r['ci_lo'])}, {f(r['ci_hi'])}]")
    print(mut_msg)
    if not write:
        print(md)
        return 0
    (root / OUT_DIR).mkdir(parents=True, exist_ok=True)
    (root / LEAGUE_MD).parent.mkdir(parents=True, exist_ok=True)
    js = {"asof": today, "commit": commit, "league": rows, "fission": fis, "ensemble": ens,
          "mutants": index, "overfit": overfit, "baseline_calls": base_calls, "weekly_call_cap": cap}
    (root / OUT_DIR / "league.json").write_text(
        json.dumps(js, ensure_ascii=False, indent=1, default=str,
                   allow_nan=True).replace("NaN", "null"), encoding="utf-8")
    (root / LEAGUE_MD).write_text(md, encoding="utf-8")
    jp = root / JOURNAL
    head = "# 진화일지 (엔진 연구용 1판) — 변이마다 '무엇을 왜 바꿨나' 한 줄\n\n> 기준 docs/research/진화엔진_기준.md 6절. 후보는 data/research/evolution/mutants/ 에만 있고 실제 비중 0.\n\n"
    old = jp.read_text(encoding="utf-8") if jp.exists() else head
    lines = journal or [f"- {today} | {mut_msg}"]
    jp.write_text(old.rstrip("\n") + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
