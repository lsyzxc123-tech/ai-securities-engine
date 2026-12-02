"""의사결정 원장 + 메타라벨 실행 (연구용, 읽기 전용, AI 호출 없음, 비용 $0).

사용법 (저장소 맨 위에서):
  python scripts/research/ledger/run.py            # 원장 다시 만들기 + 평가 + 섀도 장부 새 날짜 덧붙이기 + 현황 문서
  python scripts/research/ledger/run.py --dry-run  # 화면에만
쓰는 곳 (새 파일만): data/research/ledger/decisions.csv · meta_shadow.csv · meta_eval.json, docs/research/의사결정원장_현황.md
사전 등록: research/prereg/R-015-1.md
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build as B  # noqa: E402
import meta as M  # noqa: E402

OUT = Path("data/research/ledger")
DOC = Path("docs/research/의사결정원장_현황.md")


def f(x, fmt="+.2f"):
    return "–" if x is None or (isinstance(x, float) and math.isnan(x)) else format(x, fmt)


def commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return "?"


def report(df: pd.DataFrame, ev: dict, ref: dict, off: dict, sh: pd.DataFrame, asof: str) -> str:
    s = B.summary(df)
    L = [f"# 의사결정 원장 · 메타라벨 현황 ({asof}, 커밋 {commit()})", "",
         "> 연구용(기록만). 게이트·장부·실전 비중은 바꾸지 않는다. 기준: `research/prereg/R-015-1.md` (결과 보기 전 고정).",
         "> 결과 = Time Machine 가상 3중 장벽(목표 2R/손절 1R/10거래일 만기) — 채택·거절·관망 모두 같은 방식.", "",
         "## 1. 원장 (decisions) — 결정별", "", "| 결정 | 후보 | 결과 확정 | 신호일 | 평균 R | 이익 비율 | MAE(R) | MFE(R) | 보유일 |",
         "|---|---|---|---|---|---|---|---|---|"]
    for k, r in s.iterrows():
        L.append(f"| {k} | {int(r['후보'])} | {int(r['결과 확정']) if r['결과 확정'] == r['결과 확정'] else 0} | {int(r['신호일'])} | "
                 f"{f(r['평균 R'])} | {f(r['이익 비율'] * 100, '.0f')}% | {f(r['평균 MAE(R)'])} | {f(r['평균 MFE(R)'])} | {f(r['평균 보유일'], '.1f')} |")
    L += ["", f"- 전체 {len(df)}줄, 칸 {df.shape[1]}개. 원본: Time Machine 예측·채점, 게이트 로그, 그림자 장부 V0~V3·거절 추적(REJ), "
              "특징표, 애널리스트·부서 점수, 공식 채점. 기존 파일은 그대로 둠.",
          f"- 진입 시점 특징표 값이 있는 후보 {int(df['f_rsi14'].notna().sum())}/{len(df)}줄 "
          "(특징표는 애널리스트 종목 약 40개만 만듦 → 나머지는 학습 중앙값으로 채움. 모델이 주로 Time Machine 사전 예측·부서 수에 기댐)", "",
          "## 2. 메타라벨 모델 — Purged 5-fold (표본 밖)", ""]
    if ev.get("note"):
        L.append(f"- **{ev['note']}** — 확정 {ev['n']}건 (성공 {ev['pos']}건)")
    else:
        L += [f"- 확정 {ev['n']}건 (성공 {ev['pos']}건 = {ev['pos'] / ev['n'] * 100:.0f}%), 사용 fold {ev['folds']}, 표본 밖 예측 {ev.get('oos_n', 0)}건",
              f"- AUC {f(ev['auc'], '.3f')} (0.5 = 동전 던지기) · Brier {f(ev['brier'], '.4f')} vs 기저율 {f(ev['brier_base'], '.4f')} "
              f"→ 기술점수 {f(ev['skill'], '+.3f')} (0 초과면 기저율보다 나음)",
              "- 이 숫자는 이미 본 자료(사전 등록 전 신호일)라 **참고**다. 공식 판정은 아래 3절."]
    L += ["", "## 3. 섀도 장부 — 채택 후보 중 메타 채택만 (p ≥ 학습 기저율)", "",
          "| 구간 | 채택 후보(확정) | 신호일 | 메타 채택 | 채택 전체 평균 R | 메타 채택 평균 R | 차이 | 결론 |", "|---|---|---|---|---|---|---|---|"]
    for name, x in (("참고 (~11-24)", ref), ("공식 (11-25~)", off)):
        L.append(f"| {name} | {x['n']} | {x['days']} | {x['taken']} | {f(x['all_R'])} | {f(x['take_R'])} | {f(x['diff'])} | {x['verdict']} |")
    pend = int(sh["p"].isna().sum()) if len(sh) else 0
    L += ["", f"- 섀도 장부 {len(sh)}줄 (신호일 {sh['signal_date'].nunique() if len(sh) else 0}일, 학습 표본 부족으로 예측 없음 {pend}줄). "
              "한 번 기록한 후보는 다시 계산하지 않는다.",
          "- 결론 문구는 '기준 충족 / 미충족 / 판단 보류'만. 기준 충족이어도 실전 반영은 별도 4단계 제안."]
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    run_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    asof = run_utc[:10]
    df = B.build(B.load(), asof)
    if df.empty:
        print("후보 없음 — 아무것도 안 함")
        return 0
    ev = M.cv(df)
    sp = OUT / "meta_shadow.csv"
    old = pd.read_csv(sp) if sp.exists() and sp.stat().st_size else pd.DataFrame(columns=M.SHADOW_COLS)
    # 결과가 아직 없는 마지막 날짜들도 예측은 그날 기준으로 고정 (덧붙이기만)
    new = M.shadow(df, set(old["id"].astype(str)), run_utc)
    sh = pd.concat([old, new], ignore_index=True) if len(new) else old
    ref, off = M.compare(sh, df, False, ev["skill"]), M.compare(sh, df, True, ev["skill"])
    text = report(df, ev, ref, off, sh, asof)
    print(text)
    if a.dry_run:
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT / "decisions.csv", index=False, float_format="%.4f")
    if len(new):
        new.to_csv(sp, mode="a", header=not sp.exists() or sp.stat().st_size == 0, index=False, float_format="%.4f")
    (OUT / "meta_eval.json").write_text(json.dumps({"asof": asof, "cv": ev, "ref": ref, "official": off}, ensure_ascii=False,
                                                   indent=1, default=lambda x: None if x != x else x), encoding="utf-8")
    DOC.parent.mkdir(parents=True, exist_ok=True)
    DOC.write_text(text, encoding="utf-8")
    print(f"저장: {OUT}/decisions.csv ({len(df)}줄), meta_shadow.csv (+{len(new)}줄), {DOC}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
