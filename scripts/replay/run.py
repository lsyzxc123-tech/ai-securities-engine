"""과거 재현 실행 입구 (일회성 작업 · .github/workflows/replay-once.yml 에서만 호출).

  python scripts/replay/run.py dryrun     잠금 전 자료 시험: 자료 묶음만 임시 폴더에 만들어 봄 (AI 없음·잠금 없음·저장 없음)
  python scripts/replay/run.py check      [0] 학습 마감·기준 문서·사용 기록 점검 (잠금 안 함)
  python scripts/replay/run.py snapshot   [1] 날짜별 자료 묶음 + 누출 점검 + prepare 조건 1~3 (AI 없음)
  python scripts/replay/run.py ready      [1] 요청 만들기 + 시험 호출 1건(판단 아님) + 최악 비용 확인
  python scripts/replay/run.py lock       위가 모두 통과한 뒤에만 1회 사용 잠금
  python scripts/replay/run.py submit     [2] 판단 요청 배치 제출 (잠금 뒤에만)
  python scripts/replay/run.py collect    [2] 배치 결과 수거 (실패분 1회 재제출 → 완료 시 봉인)
  python scripts/replay/run.py score      [3] 10일 채점 + 보고서 (2026-11-19 이후)
  python scripts/replay/run.py score-h20  [4] 20일 참고 추가 (2026-12-04 이후)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from replay import check  # noqa: E402


def need(*allowed: str) -> None:
    s = check.status()
    if s not in allowed:
        raise RuntimeError(f"지금 상태 '{s}' 에서는 이 단계를 실행할 수 없음 (허용: {', '.join(map(str, allowed))})")


def dryrun() -> None:
    """AI 판단 없이 자료 받기 + prepare 조건 1~4 검사 (docs/과거재현_prepare조건.md). 결과는 저장하지 않는다."""
    import tempfile

    import pandas as pd

    from replay import snapshot
    tmp = Path(tempfile.mkdtemp(prefix="replay-dry-"))
    snapshot.SNAP = tmp
    err = None
    try:
        snapshot.build()
    except Exception as e:
        err = e
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 40)
    pd.set_option("display.max_rows", 500)
    for name, title in (("_leak_check.csv", "누출 점검 (조건 2)"), ("_live_match.csv", "실전 11-03·11-04 비교 (조건 3)"),
                        ("_share_gap.csv", "share_chg_yoy 실전 대비 100%p 넘는 차이 (조건 5, 0건이어야)"),
                        ("_blanks.csv", "재무 빈칸 날 수 — 종목별 (조건 4, 89일 중)"),
                        ("_edgar_tags.csv", "빈칸 종목의 공시 태그")):
        f = tmp / name
        if not f.exists():
            print(f"\n## {title}: 파일 없음 (그 전에 중단)")
            continue
        df = pd.read_csv(f)
        print(f"\n## {title}")
        if name == "_leak_check.csv":
            print(f"통과 {int(df['ok'].sum())}/{len(df)}일, 종목 수 최소 {df['n_tickers'].min()} 최대 {df['n_tickers'].max()}")
        elif name == "_blanks.csv":
            cols = [c for c in df.columns if c not in ("ticker", "days")]
            nz = df[df[cols].sum(axis=1) > 0]
            print(f"빈칸 있는 종목 {len(nz)}/{len(df)}")
            print(nz.to_string(index=False))
        elif name == "_edgar_tags.csv":
            x = df[df["ticker"] == "XOM"]
            print("XOM:" if len(x) else "XOM 빈칸 없음 또는 태그 없음")
            print(x.to_string(index=False) if len(x) else "")
            print(f"(전체 {len(df)}줄은 생략)")
        elif name == "_share_gap.csv":
            print(f"{len(df)}건")
            if len(df):
                print(df.to_string(index=False))
        else:
            print(df.to_string(index=False))
            sc = df[df["column"] == "share_chg_yoy"] if "column" in df else df.iloc[0:0]
            if len(sc):
                print("share_chg_yoy 최대 차이:", sc[["date", "max_abs_diff"]].to_dict("records"))
    if err is not None:
        print(f"\n결과: 조건 미충족 — {type(err).__name__}: {err}")
        raise SystemExit(1)
    print("\n결과: 조건 1~3·5 충족 (조건 4는 위 목록으로 보고)")


def main() -> None:
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    if step == "dryrun":
        dryrun()
    elif step == "check":
        check.run()
    elif step == "snapshot":
        from replay import snapshot
        from replay.common import SNAP
        if check.status() == "locked" and (SNAP / "_conditions_ok.json").exists():
            print("잠금된 자료 묶음이 이미 있음 — 다시 만들지 않음 (제출만 이어서)")
            return
        need(None, "prepare_failed")
        snapshot.build()
    elif step == "ready":
        from replay import decide
        if check.status() == "locked" and decide.is_ready():
            print("잠금된 제출 준비가 이미 있음 — 다시 만들지 않음")
            return
        need(None, "prepare_failed")
        decide.ready()
    elif step == "lock":
        from replay import decide
        from replay.common import SNAP
        if not (SNAP / "_conditions_ok.json").exists():
            raise RuntimeError("prepare 조건 1~3 통과 기록 없음 — 잠금 안 함")
        if not decide.is_ready():
            raise RuntimeError("제출 준비가 안 됨 — 잠금 안 함")
        check.run(do_lock=True)
    elif step == "submit":
        need("locked")
        from replay import decide
        decide.submit()
    elif step == "collect":
        need("submitted")
        from replay import decide
        decide.collect()
    elif step == "score":
        need("decided")
        from replay import score
        score.main()
    elif step == "score-h20":
        need("scored")
        from replay import score
        score.main(h20=True)
    else:
        print(__doc__)
        sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"실패: {type(e).__name__}: {e}")
        sys.exit(1)
