"""진화 회의 안전장치(evolve.guard_ok)·주간 요약 리그 줄 시험 — 가짜 자료만 (AI 호출·인터넷 없음).
사용법: python3 tests/evolve_guard_test.py   (실패하면 종료 코드 1)
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import evolve as EVO  # noqa: E402
import weekly_summary as W  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


def row(up=(30, 10), down=(30, 10), verdict="유지"):
    return {"dept": "a-v1", "verdict": verdict, "why": "x",
            "regimes": {"위": {"n": up[0], "m": up[1]}, "아래": {"n": down[0], "m": down[1]}}}


check("두 국면 표본 충분 + 유지 → 허용", EVO.guard_ok({"a-v1": row()}, "a-v1")[0])
check("아래 국면 표본 부족 → 보류", not EVO.guard_ok({"a-v1": row(down=(29, 10))}, "a-v1")[0])
check("신호일 부족 → 보류", not EVO.guard_ok({"a-v1": row(up=(40, 9))}, "a-v1")[0])
check("도태 후보 → 보류", not EVO.guard_ok({"a-v1": row(verdict="도태 후보")}, "a-v1")[0])
check("판정 없음(엔진 실패) → 보류", not EVO.guard_ok({}, "a-v1")[0])
check("보류 사유 문구", "국면 표본 부족" in EVO.guard_ok({"a-v1": row(down=(0, 0))}, "a-v1")[1])

# 엔진 계산이 실패해도 진화 회의는 멈추지 않고 빈 판정(= 교체 보류)
real = EVO.Path   # 엔진 파일 경로를 없는 곳으로 바꿔 실패 흉내
EVO.Path = lambda *a: real("/없는/경로/evolve.py") if a and a[0] == EVO.__file__ else real(*a)
try:
    check("엔진 실패 → 빈 dict", EVO.league_guard() == {})
finally:
    EVO.Path = real

# 주간 요약 리그 줄 (실제 저장소 기록을 읽기만)
lines = W.league_section()
check("리그 제목 줄", lines[0].startswith("📊"))
check("판정 문구는 5종만", all(any(v in x for v in ("도태 후보", "국면 약점", "유지", "상위 확실", "판단 보류")) for x in lines[1:]))
check("6줄 이하 (텔레그램 길이)", len(lines) <= 7)

print(f"\n실패 {len(fails)}건" if fails else "\n전부 통과")
sys.exit(1 if fails else 0)
