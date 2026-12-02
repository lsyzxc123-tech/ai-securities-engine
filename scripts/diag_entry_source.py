"""진단: 장부 매수가가 어디서 온 값인지 찾는다 (읽기 전용, AI 호출 없음).

종목별로 (1) 일봉(수정·비수정) (2) 진입일 1분봉(장전·장후 포함)을 받아, 장부 매수가와 같은 값이
어느 날짜·어느 시각에 있었는지 찾는다.
사용법: python scripts/diag_entry_source.py 2026-01-05 AAA=10.5 BBB=20.25
"""
import sys

import pandas as pd
import yfinance as yf

pd.set_option("display.width", 200)


def flat(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df


def main() -> None:
    day = pd.Timestamp(sys.argv[1])
    for arg in sys.argv[2:]:
        t, v = arg.split("=")
        v = float(v)
        print(f"\n===== {t} — 장부 매수가 {v} =====")
        try:
            dv = yf.Ticker(t).dividends
            dv.index = pd.to_datetime(dv.index).tz_localize(None)
            print("[배당락일·주당 배당금] 최근: " + (", ".join(f"{i:%Y-%m-%d} ${float(x):.4f}" for i, x in dv.tail(3).items()) or "없음"))
        except Exception as ex:
            print(f"[배당] 받기 실패: {type(ex).__name__}: {ex}")
        for adj in (True, False):
            d = flat(yf.download(t, start=day - pd.Timedelta(days=45), end=day + pd.Timedelta(days=6),
                                 auto_adjust=adj, progress=False))
            d.index = pd.to_datetime(d.index).tz_localize(None)
            print(f"[일봉 {'수정' if adj else '비수정'}주가] 진입일 앞뒤")
            print(d[(d.index >= day - pd.Timedelta(days=3)) & (d.index <= day + pd.Timedelta(days=4))][["Open", "High", "Low", "Close", "Volume"]].round(4).to_string())
            hit = [(i.strftime("%m-%d"), c, round(float(r[c]), 4)) for i, r in d.iterrows() for c in ("Open", "High", "Low", "Close")
                   if abs(float(r[c]) / v - 1) < 0.0005]
            print(f"  일봉 값 중 매수가와 같은 것(±0.05%): {hit or '없음'}")
            inr = [i.strftime("%m-%d") for i, r in d.iterrows() if float(r["Low"]) <= v <= float(r["High"])]
            print(f"  매수가가 일중 범위(저가~고가) 안인 날: {inr[-8:] or '없음'}")
        for iv in ("1m", "5m"):
            try:
                m = flat(yf.download(t, start=day, end=day + pd.Timedelta(days=1), interval=iv, prepost=True, progress=False))
            except Exception as ex:
                print(f"[{iv}] 받기 실패: {type(ex).__name__}: {ex}")
                continue
            if m is None or m.empty:
                print(f"[{iv}] 자료 없음")
                continue
            m.index = pd.to_datetime(m.index).tz_convert("America/New_York").tz_localize(None)
            hm = m.index.strftime("%H:%M")
            pre, reg, post = m[hm < "09:30"], m[(hm >= "09:30") & (hm < "16:00")], m[hm >= "16:00"]
            print(f"[{iv}봉, 미국 동부 시각] 전체 {len(m)}개 ({m.index[0]:%H:%M}~{m.index[-1]:%H:%M})")
            for name, s in (("장전", pre), ("정규장", reg), ("장후", post)):
                if len(s):
                    print(f"  {name}: 첫 값 {float(s['Open'].iloc[0]):.4f} ({s.index[0]:%H:%M}), 저가 {float(s['Low'].min()):.4f}, "
                          f"고가 {float(s['High'].max()):.4f}, 끝 값 {float(s['Close'].iloc[-1]):.4f}, 거래량 {int(s['Volume'].sum()):,}")
            near = m[(hm >= "09:25") & (hm <= "09:45")][["Open", "High", "Low", "Close", "Volume"]].round(4)
            print("  09:25~09:45:")
            print("  " + near.to_string().replace("\n", "\n  "))
            touch = m[(m["Low"] <= v) & (m["High"] >= v)]
            print(f"  매수가 {v} 가 봉 범위 안인 시각: " + (", ".join(touch.index.strftime("%H:%M")[:12]) + (f" 외 {len(touch) - 12}개" if len(touch) > 12 else "") if len(touch) else "없음"))
            exact = [(i.strftime("%H:%M"), c) for i, r in m.iterrows() for c in ("Open", "High", "Low", "Close") if abs(float(r[c]) - v) < 0.006]
            print(f"  매수가와 정확히 같은 값(±0.005): {exact[:10] or '없음'}")
            break


if __name__ == "__main__":
    main()
