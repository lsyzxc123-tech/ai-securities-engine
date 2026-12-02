"""진단: 보유 종목 배당락과 '조정가 소급 손절' 가능성 (읽기 전용, 수동 실행 전용, AI 호출 없음, 비용 $0).

왜: 게이트는 손절·익절을 배당 조정가로, 진입일부터 매번 다시 판정한다 (docs/자산기록_고정_제안_2026-11-12.md 3-1).
    배당락 뒤에는 과거 저가가 배당만큼 낮아져, 예전에 버틴 날이 뒤늦게 손절로 바뀔 수 있다.
하는 일 (장부·게이트는 바꾸지 않는다)
  1) 보유 종목마다 기간 안의 배당락일·주당 배당금을 찾는다 (확인 못 하면 N/A).
     배당락일이 되면 야후 배당 기록의 실제 확정 금액('확정')으로 계산한다. 그 전에는 직전 배당 기준 추정('예정')
  2) 배당락이 있으면: 조정 폭 vs (배당락 전 최저 저가 − 손절가) 를 비교해 소급 손절 가능성을 표시
  3) 기간 안에 청산된 거래 중, 실제 거래 가격으로는 손절·익절에 닿지 않은 것을 '조정가 소급 판정'으로 표시

가격: 야후 일봉, 배당 조정 안 한 실제 거래 가격 (보완 5의 3-1과 같음).
사용법: python scripts/diag_dividends.py [시작일 종료일]   (기본 2026-11-11 2026-11-24)
"""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import gate as G  # noqa: E402


def retro_risk(lows: pd.Series, prev_close: float, div: float, stop: float) -> dict:
    """배당락 전 저가(실제 가격)들이 조정 뒤 손절가에 닿는지. lows = 진입일~배당락 전날의 실제 저가."""
    if lows.empty or not prev_close:
        return {"verdict": "N/A (배당락 전 보유일 없음)"}
    factor = 1 - div / prev_close                       # 야후 조정 방식: 배당락 전 가격 × (1 − 배당 ÷ 전날 종가)
    lo = float(lows.min())
    gap, adj = lo - stop, lo * (1 - factor)             # 손절가까지 거리, 그 저가의 조정 폭
    hit = lo > stop and lo * factor <= stop
    return {"min_low": round(lo, 2), "gap": round(gap, 2), "adj": round(adj, 2),
            "verdict": "⚠️ 소급 손절 가능" if hit else ("이미 손절가 아래 (조정과 무관)" if lo <= stop else "가능성 없음")}


def dividends(t: str, start: pd.Timestamp, end: pd.Timestamp) -> tuple[list[tuple[pd.Timestamp, float, str]], str]:
    """(기간 안 배당락 [(날짜, 주당 배당금, 확정/예정)], 메모). 못 구하면 ([], 'N/A ...')."""
    import yfinance as yf
    out, note = [], ""
    try:
        tk = yf.Ticker(t)
        d = tk.dividends
        if d is not None and len(d):
            d.index = pd.to_datetime(d.index).tz_localize(None).normalize()
            out = [(k, float(v), "확정") for k, v in d[(d.index >= start) & (d.index <= end)].items()]
        if not out:                                      # 아직 지나지 않은 배당락은 기록에 없다 → 예정일 확인
            info = tk.info or {}
            ex = info.get("exDividendDate")
            if ex:
                exd = pd.Timestamp(ex, unit="s").normalize()
                if start <= exd <= end:
                    amt = info.get("lastDividendValue") or (info.get("dividendRate") or 0) / 4
                    today = pd.Timestamp.now("America/New_York").tz_localize(None).normalize()
                    # 배당락일이 됐으면 확정 금액(위 배당 기록)을 써야 한다. 기록에 아직 없으면 추정임을 분명히 표시
                    kind = "예정 (금액은 직전 배당 기준 추정)" if exd > today else "⚠️ 배당락일 지남 — 확정 금액이 아직 기록에 없음 (추정)"
                    out = [(exd, float(amt), kind)]
            if not out and not info:
                note = "N/A (배당 정보 못 받음)"
    except Exception as ex:
        note = f"N/A (조회 실패: {type(ex).__name__})"
    return out, note


def main() -> None:
    a = [x for x in sys.argv[1:] if not x.startswith("-")]
    start, end = pd.Timestamp(a[0] if a else "2026-11-11"), pd.Timestamp(a[1] if len(a) > 1 else "2026-11-24")
    book = G.load_book()
    held = book[book["status"] == "open"]
    done = book[(book["status"] == "closed") & (pd.to_datetime(book["exit_date"], errors="coerce") >= start)]
    px, _ = G.drop_unsettled(G.download(list(held["ticker"]) + list(done["ticker"]), auto_adjust=False))
    print(f"배당락·소급 손절 점검 {start:%Y-%m-%d} ~ {end:%Y-%m-%d} (보유 {len(held)}종목, 읽기 전용)\n")
    print("| 종목 | 배당락일 | 주당 배당 | 구분 | 손절가 | 배당락 전 최저 저가 | 손절가까지 거리 | 조정 폭 | 소급 손절 |")
    print("|---|---|---|---|---|---|---|---|---|")
    for _, r in held.iterrows():
        t, stop = r["ticker"], float(r["stop"])
        divs, note = dividends(t, start, end)
        if not divs:
            print(f"| {t} | {note or '기간 안 없음'} | – | – | {stop:,.2f} | – | – | – | {'N/A' if note else '해당 없음'} |")
            continue
        df = px.get(t)
        for exd, amt, kind in divs:
            if df is None:
                print(f"| {t} | {exd:%m-%d} | ${amt:.2f} | {kind} | {stop:,.2f} | N/A (시세 없음) | – | – | N/A |")
                continue
            before = df[(df.index >= pd.Timestamp(r["entry_date"])) & (df.index < exd)]
            rr = retro_risk(before["Low"], float(before["Close"].iloc[-1]) if len(before) else 0, amt, stop)
            print(f"| {t} | {exd:%m-%d} | ${amt:.2f} | {kind} | {stop:,.2f} | {rr.get('min_low', '–')} | "
                  f"{rr.get('gap', '–')} | {rr.get('adj', '–')} | {rr['verdict']} |")
    print(f"\n기간 안 청산 {len(done)}건 — 실제 거래 가격으로 다시 확인")
    print("| 종목 | 청산일 | 장부 사유 | 기준가 | 그날 실제 저가~고가 | 판정 |")
    print("|---|---|---|---|---|---|")
    for _, r in done.iterrows():
        df, day = px.get(r["ticker"]), pd.Timestamp(r["exit_date"])
        if df is None or day not in df.index or r["exit_reason"] not in ("손절", "익절"):
            print(f"| {r['ticker']} | {r['exit_date']} | {r['exit_reason']} | – | – | {'N/A (시세 없음)' if df is None or day not in df.index else '해당 없음'} |")
            continue
        lo, hi = float(df.loc[day, "Low"]), float(df.loc[day, "High"])
        lvl = float(r["stop"]) if r["exit_reason"] == "손절" else float(r["target"])
        real = lo <= lvl if r["exit_reason"] == "손절" else hi >= lvl
        print(f"| {r['ticker']} | {r['exit_date']} | {r['exit_reason']} | {lvl:,.2f} | {lo:,.2f} ~ {hi:,.2f} | "
              f"{'실제 가격으로도 같음' if real else '⚠️ 조정가 소급 판정 (실제 가격으로는 닿지 않음)'} |")


if __name__ == "__main__":
    main()
