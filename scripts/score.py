"""일일 채점

desk/candidates/*.csv 에 쌓인 부서별 추천 종목을, 실제로 그 뒤 주가가 어떻게 됐는지로 채점한다.

후보 파일 공통 형식 (부서 변환기가 만들어 줌)
  date    : 신호 날짜 (YYYY-MM-DD, 그날 장 마감 후 나온 추천)
  dept    : earnings-ai | swing-lab | chart-ai
  ticker  : 종목 코드
  score   : 부서 자체 점수 (클수록 강한 추천, 부서마다 척도 달라도 됨)

채점 방식
  진입 = 신호 다음 거래일 시가, 청산 = 진입일 포함 h거래일째 종가 (h = 5, 10, 20)
  ret_h = 종목 수익률(%), ex_h = SPY 같은 구간 대비 초과수익(%p)
  아직 h일이 안 지난 건은 빈칸(대기)으로 두고 다음 날 다시 채점한다.
"""
import argparse
from pathlib import Path

import pandas as pd
import yfinance as yf

CAND_DIR = Path("desk/candidates")   # --candidates 로 바꿀 수 있음 (에이전트 채점: desk/agents)
OUT = Path("ledger/scores.csv")      # --out 으로 바꿀 수 있음 (에이전트 채점: ledger/agent_scores.csv)
HORIZONS = [5, 10, 20]
BENCH = "SPY"


def load_candidates() -> pd.DataFrame:
    files = sorted(CAND_DIR.glob("*.csv"))
    files = [f for f in files if f.stat().st_size > 0]
    if not files:
        return pd.DataFrame()
    df = pd.concat((pd.read_csv(f) for f in files), ignore_index=True)
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    df["ticker"] = df["ticker"].astype(str).str.upper().str.replace(".", "-", regex=False)
    return df.drop_duplicates(["date", "dept", "ticker"], keep="last")


def download(tickers: list[str], start: pd.Timestamp) -> tuple[pd.DataFrame, pd.DataFrame]:
    px = yf.download(tickers, start=start.strftime("%Y-%m-%d"), auto_adjust=True,
                     progress=False, group_by="column", threads=True)
    if px is None or px.empty:
        raise RuntimeError("가격 데이터를 받지 못함 (Yahoo 차단 또는 네트워크 문제)")
    import freshness as FR   # 23시간 거래 대비 (2026-11-30): 기대 거래일 뒤 날짜의 미완성 봉(야간 첫 체결)으로 채점하지 않음
    cut_at = FR.future_cutoff()
    return px["Open"].loc[:cut_at], px["Close"].loc[:cut_at]


def score(cands: pd.DataFrame, opens: pd.DataFrame, closes: pd.DataFrame) -> pd.DataFrame:
    idx = closes.index
    rows = []
    for r in cands.itertuples(index=False):
        out = {"date": r.date.strftime("%Y-%m-%d"), "dept": r.dept, "ticker": r.ticker, "score": r.score}
        pos = idx.searchsorted(r.date, side="right")  # 신호 다음 거래일
        has_px = r.ticker in closes.columns and pos < len(idx)
        entry = opens[r.ticker].iloc[pos] if has_px else float("nan")
        b_entry = opens[BENCH].iloc[pos] if pos < len(idx) else float("nan")
        for h in HORIZONS:
            j = pos + h - 1
            ret = ex = float("nan")
            if has_px and j < len(idx) and pd.notna(entry) and entry > 0:
                ret = (closes[r.ticker].iloc[j] / entry - 1) * 100
                bench = (closes[BENCH].iloc[j] / b_entry - 1) * 100
                ex = ret - bench
            out[f"ret_{h}"] = round(ret, 3) if pd.notna(ret) else None
            out[f"ex_{h}"] = round(ex, 3) if pd.notna(ex) else None
        rows.append(out)
    return pd.DataFrame(rows)


def main() -> None:
    global CAND_DIR, OUT
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidates", default=str(CAND_DIR))
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    CAND_DIR, OUT = Path(args.candidates), Path(args.out)
    cands = load_candidates()
    if cands.empty:
        print(f"{CAND_DIR}: 후보 없음 — 채점할 것 없음")
        return
    tickers = sorted(set(cands["ticker"]) | {BENCH})
    start = cands["date"].min() - pd.Timedelta(days=5)
    opens, closes = download(tickers, start)
    result = score(cands, opens, closes)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    result.to_csv(OUT, index=False)
    done = result["ex_5"].notna().sum()
    print(f"채점 완료: 후보 {len(result)}건 중 5일 성적 확정 {done}건 → {OUT}")


if __name__ == "__main__":
    main()
