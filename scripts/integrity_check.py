"""시세·장부 무결성 점검 (읽기 전용, AI 호출 없음, 비용 $0) — 2026-11-11 추가.

장부(ledger/shadow_book.csv)의 체결 가격과 보유 종목 시세를 원본 일봉과 맞춰 본다. 장부는 바꾸지 않는다.
  1. 진입가·청산가가 그 날짜 일봉의 저가 ~ 고가 범위 안인지
  2. 진입가가 그날 시가와 0.5% 넘게 다른지
  3. 보유 종목 중 최신 거래일 시세가 빠졌거나, 종가가 전날과 똑같은 종목
가격 기준 (docs/게이트_2주점검_기준_보완5_2026-11-10.md 3-1): 야후 일봉, 배당 조정 안 한 실제 거래 가격(auto_adjust=False),
장 마감 후 확정 값(미국 동부 16:30 전이면 오늘 봉은 뺌). 장부의 체결가는 비용(매수 +0.10%, 매도 −0.10%)이 들어간 값이라
비용 적용일(costs.start_date) 이후 체결은 비용을 되돌린 가격으로 비교한다.

결과: docs/무결성점검/<기준일>.md (날짜별 한 장). 이상이 있을 때만 텔레그램 경고 문구를 만든다 (--send 일 때만 보냄).

사용법: python scripts/integrity_check.py [--entry-date 2026-11-05] [--send] [--no-write]
"""
import argparse
import os
import sys
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import gate as G  # noqa: E402  (읽기 전용으로 함수만 씀)

TOL_RANGE = 0.0005   # 저가~고가 비교 여유 (반올림 0.05%)
OPEN_DIFF = 0.005    # 진입가 vs 시가 허용 차이 0.5%
OUT_DIR = Path("docs/무결성점검")


def _bar(df: pd.DataFrame | None, day) -> pd.Series | None:
    if df is None:
        return None
    d = pd.Timestamp(day)
    return df.loc[d] if d in df.index else None


def check(book: pd.DataFrame, px: dict, rules: dict, entry_date: str | None = None) -> list[dict]:
    """이상 목록. 항목: ticker, kind, date, ledger(장부 값), raw(비용 되돌린 값), ref(비교한 원본 값), note"""
    out = []
    pos = book[book["entry_date"].notna() & pd.to_numeric(book["entry"], errors="coerce").notna()]
    if entry_date:
        pos = pos[pos["entry_date"].astype(str) == entry_date]
    for _, r in pos.iterrows():
        t, df = r["ticker"], px.get(r["ticker"])
        # 1·2. 진입가
        b = _bar(df, r["entry_date"])
        entry = float(r["entry"])
        raw_in = entry / (1 + G.slip_on(rules, r["entry_date"]))
        if b is None:
            out.append({"ticker": t, "kind": "진입일 시세 없음", "date": r["entry_date"], "ledger": entry, "raw": raw_in,
                        "ref": None, "note": "그날 일봉을 받지 못함"})
        else:
            lo, hi, op = float(b["Low"]), float(b["High"]), float(b["Open"])
            if not lo * (1 - TOL_RANGE) <= raw_in <= hi * (1 + TOL_RANGE):
                out.append({"ticker": t, "kind": "진입가가 그날 범위 밖", "date": r["entry_date"], "ledger": entry, "raw": raw_in,
                            "ref": f"{lo:.2f} ~ {hi:.2f}", "note": "그날 거래된 적 없는 가격"})
            if abs(raw_in / op - 1) > OPEN_DIFF:
                out.append({"ticker": t, "kind": "진입가 ≠ 그날 시가 (0.5% 초과)", "date": r["entry_date"], "ledger": entry,
                            "raw": raw_in, "ref": f"{op:.2f}", "note": f"차이 {(raw_in / op - 1) * 100:+.2f}%"})
        # 1. 청산가
        if pd.notna(r["exit_date"]) and pd.notna(pd.to_numeric(r["exit"], errors="coerce")) and not entry_date:
            b = _bar(df, r["exit_date"])
            ex = float(r["exit"])
            raw_out = ex / (1 - G.slip_on(rules, r["exit_date"]))
            if b is None:
                out.append({"ticker": t, "kind": "청산일 시세 없음", "date": r["exit_date"], "ledger": ex, "raw": raw_out,
                            "ref": None, "note": "그날 일봉을 받지 못함"})
            elif not float(b["Low"]) * (1 - TOL_RANGE) <= raw_out <= float(b["High"]) * (1 + TOL_RANGE):
                out.append({"ticker": t, "kind": "청산가가 그날 범위 밖", "date": r["exit_date"], "ledger": ex, "raw": raw_out,
                            "ref": f"{float(b['Low']):.2f} ~ {float(b['High']):.2f}", "note": str(r["exit_reason"])})
    # 3. 보유 종목 시세
    if not entry_date and G.BENCH in px:
        last_day = px[G.BENCH].index[-1]
        for _, r in book[book["status"] == "open"].iterrows():
            t, df = r["ticker"], px.get(r["ticker"])
            if df is None or df.index[-1] < last_day:
                out.append({"ticker": t, "kind": "보유 종목 시세 빠짐", "date": last_day.strftime("%Y-%m-%d"), "ledger": None,
                            "raw": None, "ref": None if df is None else f"마지막 {df.index[-1]:%Y-%m-%d}", "note": "최신 거래일 일봉 없음"})
            elif len(df) >= 2 and float(df["Close"].iloc[-1]) == float(df["Close"].iloc[-2]):
                out.append({"ticker": t, "kind": "종가가 전날과 똑같음", "date": last_day.strftime("%Y-%m-%d"), "ledger": None,
                            "raw": None, "ref": f"{float(df['Close'].iloc[-1]):.2f}", "note": "멈춘 시세일 수 있음 (확인 필요)"})
    return out


def telegram_text(asof: str, issues: list[dict], name: str | None = None) -> str | None:
    if not issues:
        return None
    head = f"⚠️ 시세·장부 무결성 점검 {asof[5:]}: 이상 {len(issues)}건 (장부는 바꾸지 않음)"
    body = [f"· {x['ticker']} {x['kind']} ({str(x['date'])[5:]})" for x in issues[:10]]
    doc = f"docs/무결성점검/{name or asof}.md"
    more = [f"· 외 {len(issues) - 10}건 — {doc}"] if len(issues) > 10 else [f"· 자세한 내용: {doc}"]
    return "\n".join([head] + body + more)


def report(asof: str, issues: list[dict], n_checked: int, entry_date: str | None, tg: str | None) -> str:
    f = lambda v: "–" if v is None else (f"{v:,.4f}" if isinstance(v, float) else str(v))
    lines = [f"# 시세·장부 무결성 점검 {asof}", "",
             "읽기 전용 점검이다. 장부·게이트·기준은 바꾸지 않는다 (`scripts/integrity_check.py`).", "",
             "- 가격 기준: 야후 일봉, 배당 조정 안 한 실제 거래 가격, 장 마감 후 확정 값 (보완 5의 3-1과 같음)",
             "- 장부 체결가는 비용 적용일 이후 비용(매수 +0.10%, 매도 −0.10%)을 되돌려 비교한다",
             f"- 허용 범위: 저가~고가 ±{TOL_RANGE * 100:.2f}%, 진입가 vs 시가 {OPEN_DIFF * 100:.1f}%",
             f"- 대상: {'진입일 ' + entry_date + ' 거래만' if entry_date else '장부의 모든 체결 + 보유 종목 시세'} ({n_checked}건)", "",
             f"## 결과: {'✅ 이상 없음' if not issues else f'⚠️ 이상 {len(issues)}건'}", ""]
    if issues:
        lines += ["| 종목 | 이상 | 날짜 | 장부 값 | 비용 되돌린 값 | 원본 | 메모 |", "|---|---|---|---|---|---|---|"]
        lines += [f"| {x['ticker']} | {x['kind']} | {x['date']} | {f(x['ledger'])} | {f(x['raw'])} | {f(x['ref'])} | {x['note']} |"
                  for x in issues]
        lines += ["", "## 텔레그램 경고 문구", "", "```", tg or "", "```"]
    lines += ["", "- 이 점검 결과만으로 운영 오류를 세지 않는다. 오류 여부는 게이트 기준 문서(1-1, 보완 5)대로 따로 판정한다"]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--entry-date", help="이 진입일 거래만 점검 (예: 2026-11-05)")
    ap.add_argument("--send", action="store_true", help="이상이 있으면 텔레그램으로 보냄")
    ap.add_argument("--no-write", action="store_true", help="docs 에 쓰지 않고 화면에만")
    a = ap.parse_args()
    rules = yaml.safe_load(G.RULES.read_text(encoding="utf-8"))
    book = G.load_book()
    tickers = sorted(set(book.loc[book["entry_date"].notna(), "ticker"].dropna()))
    px, _ = G.drop_unsettled(G.download(tickers, auto_adjust=False))
    asof = px[G.BENCH].index[-1].strftime("%Y-%m-%d") if G.BENCH in px else pd.Timestamp.today().strftime("%Y-%m-%d")
    issues = check(book, px, rules, a.entry_date)
    n = int((book["entry_date"].notna() & ((book["entry_date"].astype(str) == a.entry_date) if a.entry_date else True)).sum())
    name = asof + (f"_진입일{a.entry_date}" if a.entry_date else "")
    tg = telegram_text(asof, issues, name)
    text = report(asof, issues, n, a.entry_date, tg)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text)
    if not a.no_write:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / f"{name}.md").write_text(text, encoding="utf-8")
    if tg and a.send:
        import notify as N
        N.send(N.e(tg))
        print("텔레그램 경고 보냄")
    return 0   # 점검 도구라 이상이 있어도 실행은 성공으로 끝낸다 (결과는 문서로 확인)


if __name__ == "__main__":
    sys.exit(main())
