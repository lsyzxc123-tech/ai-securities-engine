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

# 2026-12-11 보안 최소 수정: PR 쪽 파일이 판정에 끼어들지 못하게 (판정 먼저·파이썬 -I·코드 경로 PR 은 시험 안 함)
import re as _re
run_sh = cand.parent / "core_pr_run.sh"
if run_sh.exists():
    src = run_sh.read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
    check("시험 본체의 파이썬은 모두 -I", not _re.search(r"\bpython3?(?! -I)\s", code.replace("python3 -I", "")) and "python3 -I" in code)
    check("단계 판정(pr_level)이 PR 쪽 실행(overlay·시험)보다 먼저", code.index("pr_level.py") < code.index("overlay.sh") < code.index('run_all "${SMOKE'))
    check(".engine 링크는 덮어쓰기 없이 (-sn, -sfn 금지)", "ln -sn" in code and "ln -sfn" not in code)
    stop = code.find('if [ "$code_n" -ne 0 ]')
    check("코드 경로 PR 은 시험 전에 멈춤", stop != -1 and stop < code.find("overlay.sh"))
    check("PR 쪽 사본으로 도는 시험 파일이 지금 main 과 다르면 시험 안 함", "diff --name-only origin/main HEAD -- 'tests/*.py'" in code)
    check("시험 전 경로 검사(core_pr_paths) 를 -I 로 부름", 'python3 -I "$E/tools/core_pr_paths.py"' in code)
paths_py = cand.parent / "core_pr_paths.py"
if paths_py.exists():
    import importlib.util as _iu
    _sp = _iu.spec_from_file_location("core_pr_paths", paths_py)
    pp = _iu.module_from_spec(_sp); _sp.loader.exec_module(pp)
    for path in ("json.py", "docs/x/helper.py", "tests/json.pyc", "tests/__pycache__/smoke_util.cpython-312.pyc",
                 "tests/mod.cpython-312-x86_64-linux-gnu.so", ".engine/tools/overlay.sh", "data/cache.pkl",
                 "docs/연구/몰래.py", "scripts/x.sh", "requirements.txt", ".github/workflows/x.yml", "noext"):
        check(f"바뀐 파일 {path!r} → 시험 안 함", pp.bad_changed([("M", path)]) == [path])
    for path in ("docs/criteria/a.md", "data/연구/표.csv", "firm/engine_params.yaml", "ops/x.json"):
        check(f"자료 파일 {path!r} → 시험함", pp.bad_changed([("A", path)]) == [])
    check("시험 파일 이름의 폴더(tests/smoke.py/a.md) → 시험 안 함", pp.bad_changed([("A", "tests/smoke.py/a.md")]) == ["tests/smoke.py/a.md"])
    check("지운 .py 는 상관없음", pp.bad_changed([("D", "scripts/old.py")]) == [])
    for mode, path in (("100644", "tests/json.pyc"), ("100644", "a/__pycache__/x"), ("100644", "x.so"), ("100644", "sitecustomize.py"),
                       ("100644", "root.py"), ("120000", "docs/link.md"), ("160000", "sub"), ("100644", ".engine/a")):
        check(f"트리 {path!r}({mode}) → 시험 안 함", pp.bad_tree([(mode, path)]) == [path])
    check("트리의 하위 폴더 .py(비공개 쪽 옛 복사본) 는 트리 검사에서 안 걸림", pp.bad_tree([("100644", "scripts/x.py")]) == [])
    raw = "M\0docs/a.md\0A\0tests/json.pyc\0D\0old.py\0".encode()
    check("diff -z 해석", pp.parse_diff(raw) == [("M", "docs/a.md"), ("A", "tests/json.pyc"), ("D", "old.py")])
    raw = "100644 blob 1\tdocs/한글 이름.md\x00120000 blob 2\tl\nk\x00".encode()
    check("ls-tree -z 해석 (한글·줄바꿈 이름)", pp.parse_tree(raw) == [("100644", "docs/한글 이름.md"), ("120000", "l\nk")])
cw = cand.parent.parent / ".github/workflows/core-pr-tests.yml"
if cw.exists():
    wsrc = "\n".join(l for l in cw.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))
    check("비공개 PR 시험 워크플로의 파이썬은 모두 -I", "python3 " in wsrc and all(m == "python3 -I" for m in _re.findall(r"python3(?: -I)?", wsrc)))

print(f"\n{'실패 ' + str(len(fails)) + '건' if fails else '모두 통과'}")
sys.exit(1 if fails else 0)
