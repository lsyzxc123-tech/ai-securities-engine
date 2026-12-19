"""부서 변환기 — 기존 저장소 결과물을 본사 공통 후보 형식으로 바꾼다 (부서 저장소는 읽기만).

공통 형식: date(신호일, 그날 종가 이후 판단), dept, ticker, score(클수록 강한 매수 추천)
결과: desk/candidates/<부서>.csv (매번 원본에서 전체를 다시 만듦 → 재실행해도 결과 동일)

부서별 원본 (2026-11-04 부서 현황 보고서 기준)
- earnings-ai : reports/YYYY-MM-DD.xlsx 중 최신 파일의 '전체 성적표' 시트
                score(-5~+5) 중 0보다 큰 것만 매수 후보. entry_date 전 거래일을 신호일로 둔다.
                0보다 작은 것은 desk/vetoes/earnings-ai.csv 로 따로 저장 (게이트의 실적 악재 거부권).
- chart-ai    : results/forward.csv 에서 source=live, judgment=Long 만. score = confidence
- chart-rules : chart-ai 의 results/candidates.csv (규칙 조건 통과 후보, AI 판단 전). source 열이 있으면 live만.
                2026-11-05 진단: 백테스트에서 AI Long(−0.51%p)이 관망(+0.65%p)보다 나빠, 규칙 후보를 별도 부서로 받아 비교
                (backtest 행은 AI가 과거를 사후에 판단한 것이라 제외)
- swing-lab   : results/screener/YYYY-MM-DD.xlsx '후보' 시트 (2026-11-04 파일로 확인)
                종목 = '티커', 점수 = 'RS63(%p)' (63일 SPY 대비 상대강도, 클수록 강함).
                스크리너도 이 값 내림차순으로 정렬해 저장한다. 열이 바뀌면 행 순서(위가 강함)로 대체.
"""
import re
import sys
from pathlib import Path

import pandas as pd

import market_calendar as MC   # 휴장일 달력 (firm/market_calendar.yaml)

ROOT = Path("depts")
OUT = Path("desk/candidates")
VETO = Path("desk/vetoes")  # 매수 후보가 아니라 게이트가 참고하는 거부 목록
TICKER_COLS = ["ticker", "Ticker", "티커", "종목", "종목코드", "symbol", "Symbol"]
SCORE_COLS = ["score", "Score", "점수", "AI점수", "종합점수", "rank_score",
              "RS63(%p)"]  # swing-lab: 63일 상대강도(%p), 클수록 강함 — 스크리너도 이 값 내림차순으로 정렬
DATED = re.compile(r"^(\d{4}-\d{2}-\d{2})\.xlsx$")


def find_col(cols, names):
    for n in names:
        if n in cols:
            return n
    return None


def read_table(path: Path, sheet=0) -> pd.DataFrame:
    """머리글이 첫 줄이 아닌 엑셀(제목 줄이 위에 있는 경우)도 종목 열이 있는 줄을 찾아 읽는다."""
    df = pd.read_excel(path, sheet_name=sheet)
    if find_col(df.columns, TICKER_COLS):
        return df
    raw = pd.read_excel(path, sheet_name=sheet, header=None, nrows=10)
    for i, row in raw.iterrows():
        if any(str(v).strip() in TICKER_COLS for v in row.values):
            return pd.read_excel(path, sheet_name=sheet, header=i)
    return pd.DataFrame()


def clean(df: pd.DataFrame, dept: str) -> pd.DataFrame:
    df = df.dropna(subset=["date", "ticker", "score"]).copy()
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    df["ticker"] = df["ticker"].astype(str).str.strip().str.upper()
    df = df[df["ticker"].str.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}")]
    df["dept"] = dept
    return df[["date", "dept", "ticker", "score"]].drop_duplicates(["date", "ticker"], keep="last")


def earnings_ai() -> pd.DataFrame:
    repo = ROOT / "earnings-ai" / "reports"
    files = sorted(p for p in repo.glob("*.xlsx") if DATED.match(p.name))
    if not files:
        raise FileNotFoundError("reports/YYYY-MM-DD.xlsx 없음")
    df = pd.read_excel(files[-1], sheet_name="전체 성적표")
    df["score"] = pd.to_numeric(df["score"], errors="coerce")
    entry = pd.to_datetime(df["entry_date"], errors="coerce")
    # 진입일 전 거래일 = 신호일 → 채점은 진입일 시가부터. 휴장일은 건너뜀 (2026-11-29 달력 — 예전 BDay 는 11-26 휴장일을 신호일로 찍음)
    df["date"] = entry.map(lambda d: pd.Timestamp(MC.prev_session(d)) if pd.notna(d) else pd.NaT)
    neg = clean(df[df["score"] < 0], "earnings-ai")  # 악재 판정 → 게이트의 거부권 목록 (매수 후보 아님)
    VETO.mkdir(parents=True, exist_ok=True)
    neg.to_csv(VETO / "earnings-ai.csv", index=False)
    print(f"  earnings-ai: 악재 판정 {len(neg)}건 → desk/vetoes/earnings-ai.csv")
    df = df[df["score"] > 0]
    print(f"  earnings-ai: {files[-1].name} '전체 성적표' 사용")
    return clean(df, "earnings-ai")


def chart_ai() -> pd.DataFrame:
    df = pd.read_csv(ROOT / "chart-ai" / "results" / "forward.csv")
    df = df[(df["source"] == "live") & (df["judgment"] == "Long")].copy()
    df["score"] = pd.to_numeric(df["confidence"], errors="coerce")
    return clean(df, "chart-ai")


DATE_COLS = ["date", "Date", "날짜", "signal_date", "scan_date", "신호일"]
RULE_SCORE_COLS = ["score", "Score", "점수", "rule_score", "rank_score", "p_up", "RS63(%p)", "rs"]


def chart_rules() -> pd.DataFrame:
    """chart-ai의 규칙 조건 통과 후보 (AI 판단 전). 진단(2026-11-05)에서 AI Long이 관망보다 나빠, 규칙 후보를 따로 받는다."""
    f = ROOT / "chart-ai" / "results" / "candidates.csv"
    df = pd.read_csv(f)
    if "source" in df:
        df = df[df["source"].astype(str).str.lower() == "live"]  # 사후 판단 기록 제외
    dcol, tcol = find_col(df.columns, DATE_COLS), find_col(df.columns, TICKER_COLS)
    if not dcol or not tcol:
        raise ValueError(f"날짜·종목 열을 찾지 못함 (열: {list(df.columns)[:12]})")
    scol = find_col(df.columns, RULE_SCORE_COLS)
    score = pd.to_numeric(df[scol], errors="coerce") if scol else 1.0
    print(f"  chart-rules: 날짜={dcol}, 종목={tcol}, 점수={scol or '없음(전부 같은 점수)'}")
    return clean(pd.DataFrame({"date": df[dcol], "ticker": df[tcol], "score": score}), "chart-rules")


def swing_lab() -> pd.DataFrame:
    files = sorted(p for p in (ROOT / "swing-lab" / "results" / "screener").glob("*.xlsx") if DATED.match(p.name))
    if not files:
        raise FileNotFoundError("results/screener/YYYY-MM-DD.xlsx 없음")
    parts, used = [], set()
    for f in files:
        df = read_table(f)
        tcol = find_col(df.columns, TICKER_COLS)
        if df.empty or not tcol:
            print(f"  swing-lab {f.name}: 종목 열을 찾지 못함 — 건너뜀 (열: {list(df.columns)[:10]})")
            continue
        scol = find_col(df.columns, SCORE_COLS)
        score = pd.to_numeric(df[scol], errors="coerce") if scol else pd.Series(range(len(df), 0, -1), index=df.index)
        used.add(f"종목={tcol}, 점수={scol or '행 순서(위가 높음)'}")
        parts.append(pd.DataFrame({"date": DATED.match(f.name).group(1), "ticker": df[tcol], "score": score}))
    print(f"  swing-lab: {len(files)}개 파일, 사용한 열: {' / '.join(sorted(used)) or '없음'}")
    if not parts:
        return pd.DataFrame(columns=["date", "dept", "ticker", "score"])
    return clean(pd.concat(parts, ignore_index=True), "swing-lab")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    problems = []
    for dept, repo, fn in [("earnings-ai", "earnings-ai", earnings_ai), ("chart-ai", "chart-ai", chart_ai),
                           ("chart-rules", "chart-ai", chart_rules), ("swing-lab", "swing-lab", swing_lab)]:
        # 폴더가 없거나, 폴더만 있고 .git 밖에 아무 파일도 없으면 가져오기(checkout)가 실패한 것이다
        # (checkout 이 실패해도 빈 폴더를 남긴다 — 2026-12-16 실제 사례). 파일 없음 오류와 구분해 원인을 로그에 남긴다.
        src = ROOT / repo
        if not src.exists() or not any(p.name != ".git" for p in src.iterdir()):
            print(f"{dept}: 저장소를 가져오지 못함 — 건너뜀 (가져오기 실패 또는 빈 폴더, 토큰 권한·GitHub 상태 확인)")
            problems.append(dept)
            continue
        try:
            df = fn()
        except Exception as e:  # 한 부서가 실패해도 나머지는 계속
            print(f"{dept}: 변환 실패 ({type(e).__name__}: {e}) — 기존 후보 파일 유지")
            problems.append(dept)
            continue
        df.to_csv(OUT / f"{dept}.csv", index=False)
        last = df["date"].max() if not df.empty else "없음"
        print(f"{dept}: 후보 {len(df)}건 (최근 신호일 {last})")
    if problems:
        # 다른 부서 결과는 이미 저장됨. 실패 코드로 끝내서 실행 기록에 '실패'로 남긴다.
        print(f"변환 못 한 부서: {', '.join(problems)} — 실패로 표시")
        sys.exit(1)


if __name__ == "__main__":
    main()
