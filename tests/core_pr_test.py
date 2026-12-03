"""비공개 저장소 PR 시험 도우미(tools/core_pr.py) 시험 — 가짜 자료만, 네트워크 없음, 비용 $0.

확인: fork·다른 사람 PR 은 시험하지 않음 / 이미 결과가 있는 커밋은 건너뜀 / 결과가 없으면 통과로 치지 않음 /
      시험 목록을 pr-tests.yml 에서 제대로 뽑음.
"""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for cand in (HERE.parent / "tools/core_pr.py", HERE.parent / ".engine/tools/core_pr.py"):
    if cand.exists():
        break
spec = importlib.util.spec_from_file_location("core_pr", cand)
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)

REPO = "own/ai-securities"
fails = []


def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


def pr(**kw):
    base = {"state": "open", "base": {"ref": "main"}, "head": {"repo": {"full_name": REPO}},
            "user": {"login": "own"}}
    base.update(kw)
    return base


check("주인이 연 같은 저장소 PR 은 시험", cp.eligible(pr(), REPO))
check("fork PR 은 시험 안 함", not cp.eligible(pr(head={"repo": {"full_name": "evil/ai-securities"}}), REPO))
check("head 저장소가 지워진 PR 은 시험 안 함", not cp.eligible(pr(head={"repo": None}), REPO))
check("다른 사람이 연 PR 은 시험 안 함", not cp.eligible(pr(user={"login": "someone"}), REPO))
check("main 이 아닌 곳 대상 PR 은 시험 안 함", not cp.eligible(pr(base={"ref": "dev"}), REPO))

check("결과 없음 → 시험", not cp.already_tested([]))
check("최신이 success → 건너뜀", cp.already_tested([{"context": "engine/smoke", "state": "success"},
                                                {"context": "engine/smoke", "state": "pending"}]))
check("최신이 pending → 다시", not cp.already_tested([{"context": "engine/smoke", "state": "pending"}]))
check("최신이 error → 다시", not cp.already_tested([{"context": "engine/smoke", "state": "error"}]))
check("다른 이름 상태는 무시", not cp.already_tested([{"context": "smoke", "state": "success"}]))

j = cp.judge(None)
check("결과 파일 없음 → 3개 모두 error", all(v[0] == "error" for v in j.values()) and set(j) == set(cp.CONTEXTS))
j = cp.judge({"smoke": 0, "gate": 0, "level": 0, "level4": False, "engine_code": 0})
check("모두 통과 → 3개 success", all(v[0] == "success" for v in j.values()))
j = cp.judge({"smoke": 1, "gate": 0, "level": 1, "level4": True, "engine_code": 0})
check("smoke 실패 → failure", j["smoke"][0] == "failure")
check("4단계 → auto-merge-ok failure", j["level"][0] == "failure" and "4단계" in j["level"][1])
j = cp.judge({"smoke": 0, "gate": 0, "level": 0, "level4": False, "engine_code": 2})
check("비공개 쪽 코드를 고친 PR → auto-merge-ok failure (엔진에서 고쳐야 함)", j["level"][0] == "failure" and "공개 엔진" in j["level"][1])
j = cp.judge({"smoke": 0, "gate": 0, "level": 0, "level4": False})
check("코드 경로 검사 결과 없음 → error (통과 아님)", j["level"][0] == "error")
j = cp.judge({"smoke": 0, "gate": 0, "level": 0, "level4": False, "engine_code": -1})
check("코드 경로 비교 실패 → error (통과 아님)", j["level"][0] == "error")
j = cp.judge({"smoke": 0, "gate": None, "level": 2, "engine_code": 0})
check("판정 오류 → auto-merge-ok error (통과 아님)", j["level"][0] == "error")
check("gate 결과 없음 → error", j["gate"][0] == "error")
check("상태 설명은 140자 이하", all(len(d) <= 140 for v in [cp.judge(None), j] for _, d in v.values()))

wf = cand.parent.parent / ".github/workflows/pr-tests.yml"
if wf.exists():
    t = cp.test_commands(wf)
    check("smoke 시험 목록에 tests/smoke.py 포함", "python tests/smoke.py" in t["smoke"])
    check("gate-report 시험 목록에 gate_report_test 포함", any("gate_report_test" in c for c in t["gate"]))
    check("시험 명령 모양이 모두 'python tests/<이름>.py'", all(cp.TEST_CMD.match(c) for c in t["smoke"] + t["gate"]))
else:
    print("SKIP pr-tests.yml 없음 (비공개 저장소 위에서 도는 경우)")

print(f"\n{'실패 ' + str(len(fails)) + '건' if fails else '모두 통과'}")
sys.exit(1 if fails else 0)
