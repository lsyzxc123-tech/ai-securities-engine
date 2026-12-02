"""연구 데이터 — 하네스(진행기)만 데이터를 받고, 실험 코드에는 구간만큼 잘라서 넘긴다.

  - 실험 코드는 데이터를 직접 받지 못한다 (코드 검사 + 실행 중 인터넷 차단)
  - 연구 단계: 연구 구간 끝까지만 잘라 cache/research.pkl 에 저장, 전체 데이터는 저장하지 않음
  - 보류 구간: AI 단계가 끝난 뒤에만 다시 받아 cache/holdout.pkl 로 넘기고, 끝나면 지움
  - 지표 계산용 앞쪽 여유분 WARMUP 거래일을 구간 앞에 붙인다 (성적은 window.start 부터 계산해야 함)
데이터 형식: {"Open"|"High"|"Low"|"Close"|"Volume": DataFrame(날짜 × 종목)}  — chart-ai conditions.download 와 같음
"""
import pickle
import sys
from pathlib import Path

import pandas as pd

DEPTS = Path("depts")
WARMUP = 300          # 거래일
DATA_START = "2015-01-01"
NAMES = {
    "sp500_daily": "S&P 500 현재 구성 종목 + SPY + ^VIX 일봉 (수정주가), chart-ai conditions.download",
    "spy_vix_daily": "SPY + ^VIX 일봉 (수정주가)",
}


def _chart_ai():
    p = str((DEPTS / "chart-ai").resolve())
    if p not in sys.path:
        sys.path.insert(0, p)
    import conditions as K
    return K


def fetch(name: str) -> dict:
    if name not in NAMES:
        raise ValueError(f"모르는 데이터 '{name}' — 쓸 수 있는 것: {', '.join(NAMES)}")
    K = _chart_ai()
    tickers = ["SPY", "^VIX"]
    if name == "sp500_daily":
        tickers = list(K.get_sp500()) + tickers
    return K.download(tickers, DATA_START, auto_adjust=True)


def clip(P: dict, window: dict, warmup: int = WARMUP) -> dict:
    idx = P["Close"].index
    start = pd.Timestamp(window["start"])
    end = idx[-1] if str(window.get("end", "latest")) == "latest" else pd.Timestamp(window["end"])
    first = int(idx.searchsorted(start))
    lo = idx[max(0, first - warmup)]
    out = {k: v.loc[lo:end].copy() for k, v in P.items()}
    if out["Close"].index.max() > end:
        raise RuntimeError("자르기 오류: 구간 끝 이후 데이터가 남음")
    return out


def save(P: dict, path: Path) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        pickle.dump(P, f)
    i = P["Close"].index
    return {"first": str(i.min().date()), "last": str(i.max().date()), "days": int(len(i)), "tickers": int(P["Close"].shape[1])}


def load(path: Path) -> dict:
    with path.open("rb") as f:
        return pickle.load(f)
