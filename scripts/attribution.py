"""성과 귀속 리포트 — 섀도 장부 손익을 추천 출처(부서·애널리스트)별로 나눈다 (2026-11-11 추가).

**기록 전용.** 판정(게이트 재점검·연구 합격)이나 기준·가중치 변경에 쓰지 않는다 (docs/성과귀속.md).
읽기만 한다: ledger/shadow_book.csv, desk/agents/<신호일>.csv, firm/gate_rules.yaml. 장부·게이트는 바꾸지 않는다. 인터넷·AI 없음.

- 부서별: 장부 depts 칸의 부서마다 (여러 부서가 같이 추천한 거래는 각 부서에 모두 센다)
- 애널리스트별: 애널리스트 데스크 거래를 그날 그 종목을 고른 정규 애널리스트에게 (여러 명이면 각자에게 모두 센다)
- 비용 반영 후: 장부는 2026-11-10 체결분부터 비용(매수·매도 각 0.10%)이 들어 있다. 그 전 체결과 보유 종목의 앞으로 팔 때 비용을
  여기서 더 빼서 모든 거래를 같은 기준으로 맞춘다
- 2026-11-05 매수가 오류 4건(장중 실행, docs/장부_원본대조_2026-11-10.md)은 본 표에서 빼고 따로 표시한다

사용법: python scripts/attribution.py [--out reports/성과귀속.md] [--print]
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import gate as G  # noqa: E402  (읽기 전용: load_book·slip_on 만 씀)

SMALL_N = 30   # 공통지표: 청산 거래 30건 전에는 "표본 적음"
import known_errors  # noqa: E402
FLAGGED = known_errors.flags()   # 따로 표시할 거래 (장부는 고치지 않음). 목록은 비공개 저장소 data/known_entry_errors.json
LABEL = {"earnings-ai": "실적 발표 AI", "chart-ai": "차트 AI", "chart-rules": "차트 규칙", "swing-lab": "스크리너",
         "analyst-desk": "애널리스트 데스크"}
BASE_DEPTS = ["earnings-ai", "chart-ai", "swing-lab", "analyst-desk"]   # 거래가 없어도 표에 보이는 부서


def trades(book: pd.DataFrame, rules: dict) -> pd.DataFrame:
    """진입한 거래마다 비용 반영 후 손익. kind = 청산 / 보유."""
    rate = float((rules.get("costs") or {}).get("slippage_bps") or 0) / 1e4
    rows = []
    for _, r in book[book["entry_date"].notna()].iterrows():
        entry, sh = pd.to_numeric(r["entry"], errors="coerce"), pd.to_numeric(r["shares"], errors="coerce")
        if pd.isna(entry) or pd.isna(sh) or sh <= 0:
            continue
        cost_in = 0.0 if G.slip_on(rules, r["entry_date"]) else entry * sh * rate   # 장부에 비용이 없던 체결만 더 뺌
        closed = r["status"] == "closed" and pd.notna(pd.to_numeric(r["pnl_usd"], errors="coerce"))
        if closed:
            ex = float(r["exit"])
            cost_out = 0.0 if G.slip_on(rules, r["exit_date"]) else ex * sh * rate
            pnl, value = float(r["pnl_usd"]) - cost_in - cost_out, None
        else:
            last = pd.to_numeric(r["last"], errors="coerce")
            px = float(last) if pd.notna(last) else float(entry)        # 현재가 없으면 매수가로 평가 (대시보드 규칙과 같음)
            value = px * sh
            pnl = (px - entry) * sh - cost_in - value * rate            # 보유 종목은 지금 판다고 보고 매도 비용까지 뺌
        rows.append({"id": r["id"], "ticker": r["ticker"], "signal_date": str(r["signal_date"]), "kind": "청산" if closed else "보유",
                     "depts": [d.strip() for d in str(r["depts"]).split(",") if d.strip() and str(r["depts"]) != "nan"],
                     "shares": float(sh), "cost_amt": float(entry) * sh, "value": value, "pnl": pnl,
                     "pnl_pct": pnl / (float(entry) * sh) * 100, "no_price": not closed and pd.isna(pd.to_numeric(r["last"], errors="coerce")),
                     "flag": FLAGGED.get(r["id"])})
    return pd.DataFrame(rows)


def analysts_for(signal_date: str, ticker: str) -> list[str]:
    f = Path("desk/agents") / f"{signal_date}.csv"
    if not f.exists():
        return ["(기록 없음)"]
    a = pd.read_csv(f)
    hit = a[(a["ticker"] == ticker) & (a["status"] == "incumbent")]["dept"].tolist()
    return hit or ["(기록 없음)"]


def summarize(t: pd.DataFrame) -> dict:
    cl, op = t[t["kind"] == "청산"], t[t["kind"] == "보유"]
    p = cl["pnl"]
    win, loss = p[p > 0].sum(), -p[p < 0].sum()
    return {"n": int(len(cl)), "win_pct": round(float((p > 0).mean() * 100), 1) if len(cl) else None,
            "avg_pnl": round(float(p.mean()), 2) if len(cl) else None,
            "avg_pct": round(float(cl["pnl_pct"].mean()), 2) if len(cl) else None,
            "realized": round(float(p.sum()), 2), "pf": round(float(win / loss), 2) if loss > 0 else None,
            "n_open": int(len(op)), "shares": round(float(op["shares"].sum())), "cost": round(float(op["cost_amt"].sum()), 2),
            "value": round(float(op["value"].sum()), 2), "unrealized": round(float(op["pnl"].sum()), 2),
            "no_price": int(op["no_price"].sum()), "small": len(cl) < SMALL_N}


def build(book: pd.DataFrame | None = None, rules: dict | None = None) -> dict:
    rules = rules or yaml.safe_load(G.RULES.read_text(encoding="utf-8"))
    t = trades(G.load_book() if book is None else book, rules)
    if t.empty:
        return {"depts": [], "analysts": [], "flagged": [], "total": None}
    main, flagged = t[t["flag"].isna()], t[t["flag"].notna()]
    depts = sorted(set(BASE_DEPTS) | {d for ds in main["depts"] for d in ds},
                   key=lambda d: (BASE_DEPTS.index(d) if d in BASE_DEPTS else 99, d))
    by_dept = [{"key": d, "label": LABEL.get(d, d), **summarize(main[main["depts"].apply(lambda ds: d in ds)])} for d in depts]
    desk = main[main["depts"].apply(lambda ds: "analyst-desk" in ds)].copy()
    desk["who"] = [analysts_for(r.signal_date, r.ticker) for r in desk.itertuples()]
    names = sorted({w for ws in desk["who"] for w in ws})
    by_an = [{"key": w, "label": w, **summarize(desk[desk["who"].apply(lambda ws: w in ws)])} for w in names]
    fl = [{"ticker": r.ticker, "kind": r.kind, "flag": r.flag, "pnl": round(r.pnl, 2), "pnl_pct": round(r.pnl_pct, 2)}
          for r in flagged.itertuples()]
    return {"depts": by_dept, "analysts": by_an, "flagged": fl, "total": summarize(main),
            "flagged_total": summarize(flagged) if len(flagged) else None}


def to_markdown(res: dict) -> str:
    f = lambda v, d=2: "–" if v is None else f"{v:,.{d}f}"
    usd = lambda v: "–" if v is None else f"{'−' if v < 0 else '+' if v > 0 else ''}${abs(v):,.0f}"
    head = ("| 출처 | 청산 거래 | 승률 | 평균 손익 | 총 손익(실현) | PF | 보유 | 주식 수 | 매수 금액 | 평가 금액 | 평가손익 | 표본 |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|---|")
    pct = lambda v, d=2: "–" if v is None else f"{v:+.{d}f}%"
    row = lambda s, name: (f"| {name} | {s['n']} | {'–' if s['win_pct'] is None else f(s['win_pct'], 1) + '%'} | "
                           f"{usd(s['avg_pnl'])}{'' if s['avg_pct'] is None else ' (' + pct(s['avg_pct']) + ')'} | {usd(s['realized'])} | "
                           f"{f(s['pf'])} | {s['n_open']} | {s['shares']:,} | ${s['cost']:,.0f} | ${s['value']:,.0f}"
                           f"{' ⚠️' if s['no_price'] else ''} | {usd(s['unrealized'])} | {'표본 적음' if s['small'] else ''} |")
    L = [f"# 성과 귀속 리포트 ({datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC)", "",
         "**기록 전용 — 판정(게이트 재점검·연구 합격)이나 기준·가중치 변경에 쓰지 않는다.** 방법: `docs/성과귀속.md`", "",
         "- 비용 반영 후 (매수·매도 각 0.10%, 11-10 전 체결분과 보유 종목의 매도 비용까지 이 리포트에서 뺌)",
         f"- 청산 거래 {SMALL_N}건 미만은 '표본 적음' — 우연의 영향이 큼",
         "- 여러 부서·여러 애널리스트가 같이 추천한 거래는 각각에 모두 센다 → 부서별 합은 전체 합보다 클 수 있음",
         "- 11-05 매수가 오류 4건은 아래 표에서 빼고 맨 아래 따로 표시", ""]
    for title, items in (("## 부서별", res["depts"]), ("## 애널리스트별 (애널리스트 데스크 거래)", res["analysts"])):
        L += [title, "", head] + [row(s, s["label"]) for s in items]
        if title.startswith("## 부서별") and res["total"]:
            L.append(row(res["total"], "**합계 (중복 없이)**"))
        L.append("")
    if res["flagged"]:
        L += ["## 따로 표시: 11-05 매수가 오류 4건 (장부는 고치지 않음)", "", "| 종목 | 상태 | 손익(비용 반영) |", "|---|---|---|"]
        L += [f"| {x['ticker']} | {x['kind']} | {usd(x['pnl'])} ({x['pnl_pct']:+.2f}%) |" for x in res["flagged"]]
        L += [f"| **합계** | | {usd(res['flagged_total']['realized'] + res['flagged_total']['unrealized'])} |", ""]
    L.append("⚠️ = 현재가가 없는 보유 종목이 있어 그 종목은 매수가로 평가")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="reports/성과귀속.md")
    ap.add_argument("--print", action="store_true")
    a = ap.parse_args()
    md = to_markdown(build())
    if a.print:
        print(md)
    else:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(md, encoding="utf-8")
        print(f"성과 귀속 리포트 → {a.out}")
        print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
