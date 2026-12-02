"""CIO 자본 배분 실행 (섀도 전용, 연구용, AI 호출 없음, 비용 $0).

사용법 (저장소 맨 위에서):
  python scripts/research/cio/run.py             # 시세 받기(SPY·^VIX) → 국면·비중 덧붙이기 → 장부·현황
  python scripts/research/cio/run.py --no-prices # 시세 없이 (국면 '미확인' — 시험·인터넷 막힌 곳)
  python scripts/research/cio/run.py --dry-run   # 화면에만
쓰는 곳 (새 파일만): data/research/cio/regime.csv · weights.csv (덧붙이기만) · book.csv · eval.json · 현황.md
사전 등록: research/prereg/R-016-1.md. 실전 비중(firm/tunable.yaml)·등록부·도태는 건드리지 않는다.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cio as C  # noqa: E402

OUT = Path("data/research/cio")
DOC = OUT / "현황.md"   # data/research 아래 — 연구 도구 워크플로가 통째로 저장
SCORES = Path("ledger/agent_scores.csv")


def fetch() -> tuple[pd.Series, pd.Series]:
    import yfinance as yf
    start = (datetime.now(timezone.utc) - timedelta(days=500)).date().isoformat()
    end = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    out = []
    for t in ("SPY", "^VIX"):
        try:
            d = yf.download(t, start=start, end=end, auto_adjust=False, progress=False)
            c = d["Close"]
            out.append((c.iloc[:, 0] if isinstance(c, pd.DataFrame) else c).dropna())
        except Exception as e:  # noqa: BLE001
            print(f"  시세 받기 실패: {t} ({type(e).__name__})")
            out.append(pd.Series(dtype=float))
    return out[0], out[1]


def f(x, fmt="+.2f"):
    return "–" if x is None or (isinstance(x, float) and math.isnan(x)) else format(x, fmt)


def report(w: pd.DataFrame, reg: pd.DataFrame, bk: pd.DataFrame, ref: dict, off: dict, asof: str) -> str:
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    except Exception:  # noqa: BLE001
        sha = "?"
    L = [f"# CIO 자본 배분 현황 ({asof}, 커밋 {sha})", "",
         "> 섀도 전용(기록만). 실전 비중·데스크·게이트·도태는 바꾸지 않는다. CIO 는 비중만, 도태는 승격 심사소 결과로만.",
         "> 기준: `research/prereg/R-016-1.md` (결과 보기 전 고정).", ""]
    if len(w):
        last = w[w["date"] == w["date"].max()]
        r = last.iloc[0]
        L += [f"## 1. 오늘 국면·비중 ({r['date']})", "",
              f"- 추세 **{r['trend']}**, VIX {f(r['vix'], '.1f')} (**{r['vix_bucket']}**) → Thompson 칸 `{r['cell']}`", "",
              "| 애널리스트 | CIO 비중 | 같은 비중 | 사후 성공률 α/(α+β) | 확정 기록 |", "|---|---|---|---|---|"]
        for x in last.sort_values("weight", ascending=False).itertuples():
            L.append(f"| {x.analyst} | {x.weight * 100:.0f}% | {x.ew_weight * 100:.0f}% | {x.alpha / (x.alpha + x.beta) * 100:.0f}% | {int(x.n_known)}건 |")
    if len(reg):
        cnt = reg[reg.index >= "2026-07-01"]["cell"].value_counts()
        L += ["", "## 2. 국면 분포 (2026-07-01 이후 거래일)", "", " · ".join(f"{k} {v}일" for k, v in cnt.items()) or "–"]
    L += ["", "## 3. 가상 장부 (10칸 돌려쓰기, 비용 반영)", "",
          "| 구간 | 확정 신호일 | 추천 | CIO | 같은 비중 | SPY | CIO MDD | 같은 비중 MDD | SPY MDD | CIO−같은 비중 (하루) | 결론 |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, x in (("참고 (~11-24)", ref), ("공식 (11-25~)", off)):
        L.append(f"| {name} | {x['days']} | {x['picks']} | {f(x['cio_ret'])}% | {f(x['ew_ret'])}% | {f(x['spy_ret'])}% | "
                 f"{f(x['cio_mdd'], '.2f')}% | {f(x['ew_mdd'], '.2f')}% | {f(x['spy_mdd'], '.2f')}% | {f(x['diff_mean'], '+.3f')}%p | {x['verdict']} |")
    L += ["", "- 결론 문구는 '기준 충족 / 미충족 / 판단 보류'만. 기준 충족이어도 실전 비중 반영은 별도 4단계 제안.",
          f"- 비중 기록 {w['date'].nunique() if len(w) else 0}신호일 (날짜별 한 번 쓰고 고치지 않음)."]
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-prices", action="store_true")
    a = ap.parse_args(argv)
    run_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not SCORES.exists():
        print("채점 기록 없음 — 아무것도 안 함")
        return 0
    pk = C.picks(pd.read_csv(SCORES))
    rp = OUT / "regime.csv"
    old_reg = pd.read_csv(rp, index_col="date") if rp.exists() and rp.stat().st_size else pd.DataFrame()
    new_reg = pd.DataFrame()
    if not a.no_prices:
        spy, vix = fetch()
        if len(spy):
            r = C.regimes(spy, vix)
            new_reg = r[~r.index.isin(old_reg.index)] if len(old_reg) else r
    reg = pd.concat([old_reg, new_reg]) if len(new_reg) else old_reg
    if len(reg):
        reg.index = reg.index.astype(str)
    wp = OUT / "weights.csv"
    old_w = pd.read_csv(wp) if wp.exists() and wp.stat().st_size else pd.DataFrame(columns=["date"])
    new_w = C.allocate(pk, reg if len(reg) else pd.DataFrame(columns=["trend", "vix", "vix_bucket", "cell"]),
                       set(old_w["date"].astype(str)), run_utc, need_regime=not a.no_prices)
    if not a.no_prices and not len(reg):
        print("시세(SPY) 없음 — 비중 기록 보류 (다음 실행 때 처리)")
    w = pd.concat([old_w, new_w], ignore_index=True) if len(new_w) else old_w
    w["date"] = w["date"].astype(str)
    bk = C.book(w, pk) if len(w) else pd.DataFrame(columns=["date", "cell", "picks", "cio", "ew", "spy"])
    ref, off = C.evaluate(bk, False), C.evaluate(bk, True)
    asof = run_utc[:10]
    text = report(w, reg, bk, ref, off, asof)
    print(text)
    if a.dry_run:
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    if len(new_reg):
        new_reg.to_csv(rp, mode="a", header=not rp.exists() or rp.stat().st_size == 0, float_format="%.4f")
    if len(new_w):
        new_w.to_csv(wp, mode="a", header=not wp.exists() or wp.stat().st_size == 0, index=False, float_format="%.4f")
    bk.to_csv(OUT / "book.csv", index=False, float_format="%.5f")
    (OUT / "eval.json").write_text(json.dumps({"asof": asof, "ref": ref, "official": off}, ensure_ascii=False, indent=1,
                                              default=lambda x: None if x != x else x), encoding="utf-8")
    DOC.parent.mkdir(parents=True, exist_ok=True)
    DOC.write_text(text, encoding="utf-8")
    print(f"저장: 국면 +{len(new_reg)}일, 비중 +{new_w['date'].nunique() if len(new_w) else 0}신호일, {DOC}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
