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

# ---- 작업 분리 (2026-12-11 감사): 단계 판정은 PR 쪽 파일을 실행하지 않는 judge 작업 것만 쓴다 ----
import json as _json  # noqa: E402
import os as _os  # noqa: E402
import shutil as _shutil  # noqa: E402
import subprocess as _sp  # noqa: E402
import tempfile as _tf  # noqa: E402

forged = {"smoke": 0, "gate": 0, "level": 0, "level4": False, "engine_code": 0}
m = cp.merge({"level": 1, "level4": True, "engine_code": 0}, forged)
check("test 작업이 보낸 판정 칸(level 등)은 무시 — judge 판정 그대로", m["level"] == 1 and m["level4"] is True)
check("test 작업 위조로 auto-merge-ok 통과 불가", cp.judge(m)["level"][0] == "failure")
check("judge 결과 없음 → 3개 모두 error", all(v[0] == "error" for v in cp.judge(cp.merge(None, forged)).values()))
m = cp.merge({"level": 0, "level4": False, "engine_code": 0}, None)
check("시험 결과 없음 → smoke·gate error (통과 아님)", cp.judge(m)["smoke"][0] == "error" and cp.judge(m)["gate"][0] == "error")

with _tf.TemporaryDirectory() as tmp:
    w = Path(tmp)
    cp.cmd_unpack(w, "todo", '[{"number": 5, "sha": "' + "a" * 40 + '", "created_at": "x"}]')
    check("unpack todo: 올바른 형식만 씀", _json.loads((w / "todo.json").read_text())[0]["number"] == 5)
    (w / "todo.json").unlink()
    cp.cmd_unpack(w, "todo", '[{"number": "5; rm -rf /", "sha": "zz"}]')
    check("unpack todo: 번호·SHA 형식이 틀리면 안 씀", not (w / "todo.json").exists())
    cp.cmd_unpack(w, "judge", '{"../x": {"level": 0}, "7": {"level": 0, "level4": false, "engine_code": 0}}')
    check("unpack judge: 숫자 번호만 파일로 (경로 문자 거부)", (w / "7.judge.json").exists() and not (w.parent / "x.judge.json").exists())
    cp.cmd_unpack(w, "tests", "not json")
    check("unpack: JSON 아니면 아무것도 안 씀", not list(w.glob("*.tests.json")))

# 워크플로 구조: PR 쪽 파일이 도는 test 작업에는 상태 쓰기·쓰기 토큰이 없다
wf2 = cand.parent.parent / ".github/workflows/core-pr-tests.yml"
if wf2.exists():
    import yaml  # noqa: E402
    jobs = yaml.safe_load(wf2.read_text(encoding="utf-8"))["jobs"]
    txt = {k: _json.dumps(v, ensure_ascii=False) for k, v in jobs.items()}
    check("작업 3개 judge·test·report", set(jobs) == {"judge", "test", "report"})
    check("test 작업에 CORE_PR_TOKEN·STATE_REPO_TOKEN 없음", "CORE_PR_TOKEN" not in txt["test"] and "STATE_REPO_TOKEN" not in txt["test"])
    check("test 작업은 pip 캐시를 쓰지 않음", "cache" not in txt["test"])
    check("judge 작업은 시험(core_pr_run.sh)을 돌리지 않음", "core_pr_run.sh" not in txt["judge"])
    check("judge 작업은 PR 을 풀지 않음 (bare 로 받기)", "--bare" in txt["judge"] and "checkout -q --detach" not in txt["judge"])
    check("report 작업은 PR 을 가져오지 않음", "refs/pull" not in txt["report"] and "core_pr_run.sh" not in txt["report"])
    check("report 는 judge 성공일 때만", "needs.judge.result == 'success'" in jobs["report"]["if"])

# judge 스크립트: PR 이 넣은 루트 파이썬 파일·.engine 폴더는 코드 경로로 잡혀 auto-merge-ok 실패 (git 있는 곳에서만)
judge_sh = cand.parent / "core_pr_judge.sh"
if judge_sh.exists() and _shutil.which("git"):
    with _tf.TemporaryDirectory() as tmp:
        root = Path(tmp)
        eng = root / "ws/.engine"
        _shutil.copytree(cand.parent.parent, eng, ignore=_shutil.ignore_patterns(".git", "__pycache__"))
        work = root / "work"
        todo = []

        def g(d, *a):
            return _sp.run(["git", "-C", str(d), *a], check=True, capture_output=True, text=True).stdout.strip()

        for n, extra in ((1, None), (2, "json.py"), (3, ".engine/tools/overlay.sh"), (4, "docs/note.md")):
            d = work / "prs" / str(n)
            (d / "ops").mkdir(parents=True)
            g(d, "init", "-q")
            g(d, "config", "user.email", "t@t")
            g(d, "config", "user.name", "t")
            (d / "ops/level4_paths.txt").write_text("file ^docs/criteria/\n")
            (d / "docs").mkdir()
            (d / "docs/note.md").write_text("a\n")
            g(d, "add", "-A")
            g(d, "commit", "-qm", "base")
            g(d, "update-ref", "refs/remotes/origin/main", "HEAD")
            (d / "docs/note.md").write_text("b\n")
            if extra and extra != "docs/note.md":
                (d / extra).parent.mkdir(parents=True, exist_ok=True)
                (d / extra).write_text("print('x')\n")
            g(d, "add", "-A")
            g(d, "commit", "-qm", "pr")
            todo.append({"number": n, "sha": g(d, "rev-parse", "HEAD"), "created_at": "2026-12-11T00:00:00Z"})
            (work / f"{n}.body").write_text("")
        (work / "todo.json").write_text(_json.dumps(todo))
        env = dict(_os.environ, GITHUB_WORKSPACE=str(root / "ws"), WORK=str(work))
        _sp.run(["bash", str(eng / "tools/core_pr_judge.sh")], env=env, capture_output=True, text=True, timeout=120)
        res = {n: _json.loads((work / f"{n}.judge.json").read_text()) for n in (1, 2, 3, 4)}
        check("judge: 문서만 바꾼 PR → 자동 머지 가능", cp.judge(cp.merge(res[1], forged))["level"][0] == "success")
        check("judge: 루트 json.py 넣은 PR → 코드 경로로 자동 머지 금지", res[2]["engine_code"] > 0
              and cp.judge(cp.merge(res[2], forged))["level"][0] == "failure")
        check("judge: .engine 폴더 넣은 PR → 코드 경로로 자동 머지 금지", res[3]["engine_code"] > 0
              and cp.judge(cp.merge(res[3], forged))["level"][0] == "failure")
else:
    print("SKIP judge 스크립트 시험 (git 또는 스크립트 없음)")

print(f"\n{'실패 ' + str(len(fails)) + '건' if fails else '모두 통과'}")
sys.exit(1 if fails else 0)
