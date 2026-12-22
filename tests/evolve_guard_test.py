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

# 기록만 모드 (애널리스트 지침 동결 기간) — 임시 폴더, 가짜 자료, AI 호출 없음
import json  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402
from datetime import date, timedelta  # noqa: E402

import pandas as pd  # noqa: E402

with tempfile.TemporaryDirectory() as td:
    lv = real(td) / "level4.txt"
    lv.write_text("freeze_path 2099-01-01 ^agents/.*\\.md$\n", encoding="utf-8")
    check("동결 중 → 기록만", EVO.record_only(date(2026, 1, 1), lv)[0])
    check("동결 마지막 날도 기록만", EVO.record_only(date(2099, 1, 1), lv)[0])
    ap = real(td) / "apply.txt"
    ap.write_text("apply_until 2099-01-10  # 승인\n", encoding="utf-8")
    check("동결 다음 날 + 승인 파일 → 원래대로", not EVO.record_only(date(2099, 1, 2), lv, ap)[0])
    check("승인 날짜 마지막 날도 반영", not EVO.record_only(date(2099, 1, 10), lv, ap)[0])
    check("승인 날짜 지남 → 제안만", EVO.record_only(date(2099, 1, 11), lv, ap)[0])
    check("동결 다음 날 + 승인 파일 없음 → 제안만", EVO.record_only(date(2099, 1, 2), lv, real(td) / "no.txt")[0])
    ap.write_text("apply_until 날짜아님\n", encoding="utf-8")
    check("승인 파일 깨짐 → 제안만", EVO.record_only(date(2099, 1, 2), lv, ap)[0])
    ap.write_text("apply_until 2099-01-10\n", encoding="utf-8")
    check("동결 중이면 승인 파일이 있어도 기록만", EVO.record_only(date(2098, 12, 1), lv, ap)[0])
    lv.write_text("freeze_path 2099-01-01 ^prompts/.*\\.md$\n", encoding="utf-8")
    check("다른 경로만 동결 + 승인 → 원래대로", not EVO.record_only(date(2026, 1, 1), lv, ap)[0])
    check("동결 목록 없음 → 안전 쪽(기록만)", EVO.record_only(date(2026, 1, 1), real(td) / "none.txt")[0])
    lv.write_text("freeze_path 날짜아님 ^agents/\n", encoding="utf-8")
    check("동결 목록 깨짐 → 안전 쪽(기록만)", EVO.record_only(date(2026, 1, 1), lv)[0])


def run_meeting(freeze_until: str, approved: bool = True) -> dict:
    """정규 1명(표본 충분, 섀도 없음 → 변이 대상)인 가짜 저장소에서 회의 1회. 반환: 결과 요약."""
    here, calls = os.getcwd(), []
    with tempfile.TemporaryDirectory() as td:
        root = real(td)
        for d in ("agents", "ledger", "firm", "prompts", "reports", "ops"):
            (root / d).mkdir()
        (root / "firm/limits.yaml").write_text((REPO / "firm/limits.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        (root / "ops/level4_paths.txt").write_text(f"freeze_path {freeze_until} ^agents/.*\\.md$\n", encoding="utf-8")
        if approved:
            (root / "ops/evolve_apply.txt").write_text("apply_until 2099-12-31\n", encoding="utf-8")
        (root / "prompts/mutator.md").write_text("변이 지침", encoding="utf-8")
        (root / "agents/a-v1.md").write_text("부모 지침\n", encoding="utf-8")
        reg = {"agents": [{"id": "a-v1", "file": "agents/a-v1.md", "style": "s", "status": "incumbent",
                           "parent": None, "created": "2020-01-01", "family": "a"}], "fission_log": []}
        (root / "agents/registry.json").write_text(json.dumps(reg), encoding="utf-8")
        days = pd.bdate_range(end=date.today() - timedelta(days=20), periods=40)
        rows = [{"date": d.strftime("%Y-%m-%d"), "dept": "a-v1", "ticker": f"T{i}", "score": 50 + i,
                 "ret_5": 0, "ex_5": 0, "ret_10": 0, "ex_10": -1.0 + 0.01 * i, "ret_20": 0, "ex_20": 0}
                for d in days for i in range(5)]
        pd.DataFrame(rows).to_csv(root / "ledger/agent_scores.csv", index=False)
        before = (root / "agents/registry.json").read_text(encoding="utf-8")
        old_call, old_guard = EVO.call, EVO.league_guard
        EVO.league_guard = lambda: {}     # 리그 계산은 위에서 따로 시험 (여기선 가짜 저장소라 자료 없음)

        def fake_call(*a, **k):
            calls.append(a)
            return json.dumps({"prompt": "새 지침 " * 30, "style": "s2", "change_summary": "c", "fission_idea": ""})
        EVO.call = fake_call
        os.chdir(root)
        try:
            EVO.main()
            return {"calls": len(calls), "reg_same": (root / "agents/registry.json").read_text(encoding="utf-8") == before,
                    "files": sorted(p.name for p in (root / "agents").iterdir()),
                    "journal": (root / "reports/진화일지.md").read_text(encoding="utf-8")}
        finally:
            os.chdir(here)
            EVO.call, EVO.league_guard = old_call, old_guard


r = run_meeting("2099-01-01")
check("기록만: AI 호출 0", r["calls"] == 0)
check("기록만: 등록부 그대로", r["reg_same"])
check("기록만: 새 지침 파일 없음", r["files"] == ["a-v1.md", "registry.json"])
check("기록만: 진화일지에 모드 표시·변이 후보 제안", "기록만 모드" in r["journal"] and "변이 후보: a 계열" in r["journal"])
check("기록만: 회의 제목 줄 유지 (중복 실행 가드가 읽음)", "주간 진화 회의" in r["journal"])
r = run_meeting("2000-01-01", approved=False)
check("동결 끝났어도 승인 없으면: AI 호출 0·등록부 그대로·새 지침 없음", r["calls"] == 0 and r["reg_same"] and r["files"] == ["a-v1.md", "registry.json"])
check("동결 끝났어도 승인 없으면: 진화일지에 제안만 표시", "기록만 모드" in r["journal"] and "제안만" in r["journal"] and "변이 후보: a 계열" in r["journal"])
r = run_meeting("2000-01-01")
check("동결 끝난 뒤 + 승인: 원래대로 변이 투입 (지침 파일·등록부 반영)", r["calls"] >= 1 and "a-v2.md" in r["files"] and not r["reg_same"])
check("동결 끝난 뒤: 기록만 표시 없음", "기록만 모드" not in r["journal"])

# 주간 요약 리그 줄 (실제 저장소 기록을 읽기만)
lines = W.league_section()
check("리그 제목 줄", lines[0].startswith("📊"))
check("판정 문구는 5종만", all(any(v in x for v in ("도태 후보", "국면 약점", "유지", "상위 확실", "판단 보류")) for x in lines[1:]))
check("6줄 이하 (텔레그램 길이)", len(lines) <= 7)

print(f"\n실패 {len(fails)}건" if fails else "\n전부 통과")
sys.exit(1 if fails else 0)
