"""0승 원인 해부 (읽기 전용, AI 호출 없음) — 청산 손실을 시장·선택·규칙으로 나눈다.

거래마다:  실현 수익률(%) = 시장(SPY 10일) + 선택(SPY 대비 10일 초과) + 규칙(실현 − 10일 그냥 보유)
  - 시장·선택은 공식 채점(ledger/scores.csv: 다음 날 시가 → 10거래일째 종가)에서 온다.
  - 규칙 = 손절·익절·만료 체결이 '10일 그냥 보유'와 달라진 몫 (게이트 진입·손절 규칙 효과). 가격 조정 차이도 여기 섞인다.
사용법: python scripts/research/evolution/autopsy.py   (표를 화면에 출력)
"""
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
FIRST_END = "2026-11-10"            # 1차 기간 끝 (재점검 2026-11-11~11-24)


def decompose(root: Path = ROOT) -> pd.DataFrame:
    b = pd.read_csv(root / "ledger/shadow_book.csv")
    b = b[b["status"] == "closed"].copy()
    s = pd.read_csv(root / "ledger/scores.csv").drop_duplicates(["date", "ticker"])
    m = b.merge(s[["date", "ticker", "ret_10", "ex_10"]], left_on=["signal_date", "ticker"],
                right_on=["date", "ticker"], how="left")
    m["실현"] = (m["exit"] / m["entry"] - 1) * 100
    m["시장"] = m["ret_10"] - m["ex_10"]
    m["선택"] = m["ex_10"]
    m["규칙"] = m["실현"] - m["ret_10"]
    m["기간"] = m["exit_date"].map(lambda d: "1차" if d <= FIRST_END else "재점검")
    return m


def main() -> int:
    m = decompose()
    cols = ["id", "depts", "기간", "exit_reason", "r_multiple", "실현", "시장", "선택", "규칙"]
    print(m[cols].round(2).to_string(index=False))
    ok = m.dropna(subset=["ex_10"])
    print(f"\n분해 가능 {len(ok)}/{len(m)}건")
    for key in ("기간", "depts", "exit_reason"):
        print("\n" + ok.groupby(key)[["실현", "시장", "선택", "규칙"]].agg(["sum", "mean"]).round(2).to_string())
    print("\n합계", ok[["실현", "시장", "선택", "규칙"]].sum().round(2).to_dict())
    print("선택 양수 건", int((ok["선택"] > 0).sum()), "/", len(ok))
    return 0


if __name__ == "__main__":
    sys.exit(main())
