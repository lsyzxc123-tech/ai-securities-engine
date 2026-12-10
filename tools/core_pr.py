#!/usr/bin/env python3
"""비공개 저장소(ai-securities) PR 을 공개 엔진에서 시험하는 도우미 (2026-12-03).

비공개 저장소 Actions 가 무료 한도 때문에 못 돌 때, 핵심 PR 의 필수 시험(smoke·auto-merge-ok·gate-report)을
여기서 돌리고 결과를 그 PR 의 커밋 상태(commit status)로 남긴다. 워크플로: .github/workflows/core-pr-tests.yml

명령 (출력은 tools/quiet.sh 로 비공개 기록에만 남는다):
  select   시험할 PR 을 골라 $WORK/todo.json, PR 본문 $WORK/<번호>.body 를 쓴다
  pending  고른 PR 의 커밋에 '시험 중' 상태를 남긴다
  report   $WORK/<번호>.judge.json(단계 판정)·<번호>.tests.json(시험)을 합쳐 상태 3개를 남긴다 (없으면 error)
  pack K   작업 사이에 넘길 결과(K = todo·judge·tests)를 한 줄 JSON 으로 출력
  unpack K 환경 변수 PACK 의 JSON 을 다시 파일로 (형식이 틀리면 안 씀)
  tests    pr-tests.yml 의 smoke·gate-report 시험 명령을 뽑아 한 줄씩 출력 (같은 목록을 두 곳에 적지 않게)

환경 변수: CORE_PR_TOKEN (PR 읽기 + 커밋 상태 쓰기만), CORE_REPO (owner/name), WORK (작업 폴더),
           RUN_URL (이 실행 주소), FORCE_PR (선택 — 이미 시험한 커밋이라도 다시)
외부 라이브러리 없음 (tests 명령만 pyyaml).
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

CONTEXTS = {"smoke": "engine/smoke", "level": "engine/auto-merge-ok", "gate": "engine/gate-report"}
MAX_PRS = 6          # 한 번에 시험할 PR 수 (나머지는 다음 실행)
DONE = {"success", "failure"}   # error(시험이 안 끝남)는 다음 실행에서 다시
PR_TESTS = Path(__file__).resolve().parents[1] / ".github/workflows/pr-tests.yml"
TEST_CMD = re.compile(r"^python3? tests/[A-Za-z0-9_]+\.py$")


def api(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['CORE_REPO']}{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {os.environ['CORE_PR_TOKEN']}",
                 "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=30) as r:
        txt = r.read().decode()
        return json.loads(txt) if txt else {}


def eligible(pr: dict, repo: str) -> bool:
    """시험해도 되는 PR: main 대상, 같은 저장소 가지(fork 아님), 저장소 주인이 연 PR."""
    owner = repo.split("/")[0]
    head_repo = ((pr.get("head") or {}).get("repo") or {}).get("full_name")
    return (pr.get("state") == "open"
            and (pr.get("base") or {}).get("ref") == "main"
            and head_repo == repo
            and (pr.get("user") or {}).get("login") == owner)


def already_tested(statuses: list[dict]) -> bool:
    """이 커밋에 engine/smoke 의 최종 결과가 이미 있으면 True (목록은 최신 순)."""
    mine = [s for s in statuses if s.get("context") == CONTEXTS["smoke"]]
    return bool(mine) and mine[0].get("state") in DONE


def set_status(sha: str, key: str, state: str, desc: str) -> None:
    api("POST", f"/statuses/{sha}", {"state": state, "context": CONTEXTS[key],
                                     "description": desc[:140], "target_url": os.environ.get("RUN_URL", "")})


def cmd_select(work: Path) -> int:
    repo, force = os.environ["CORE_REPO"], os.environ.get("FORCE_PR", "").strip()
    prs, page = [], 1
    while True:
        b = api("GET", f"/pulls?state=open&base=main&per_page=100&page={page}")
        prs += b
        if len(b) < 100:
            break
        page += 1
    todo = []
    for pr in sorted(prs, key=lambda p: p["number"]):
        n, sha = pr["number"], pr["head"]["sha"]
        if not eligible(pr, repo):
            print(f"#{n} 건너뜀: fork·다른 사람 PR·main 대상 아님")
            continue
        if str(n) != force and already_tested(api("GET", f"/commits/{sha}/statuses?per_page=100")):
            continue
        todo.append({"number": n, "sha": sha, "created_at": pr["created_at"]})
        (work / f"{n}.body").write_text(pr.get("body") or "", encoding="utf-8")
        if len(todo) >= MAX_PRS:
            break
    (work / "todo.json").write_text(json.dumps(todo), encoding="utf-8")
    print(f"시험할 PR {len(todo)}개: {[t['number'] for t in todo]}")
    return 0


def cmd_pending(work: Path) -> int:
    for t in json.loads((work / "todo.json").read_text()):
        for key in CONTEXTS:
            set_status(t["sha"], key, "pending", "공개 엔진에서 시험 중")
    return 0


def judge(res: dict | None) -> dict[str, tuple[str, str]]:
    """결과 → 상태 3개. 결과가 없거나 모자라면 error (통과로 치지 않는다)."""
    if not res:
        return {k: ("error", "시험이 끝나지 않음 — 다음 실행에서 다시") for k in CONTEXTS}
    out = {}
    smoke = res.get("smoke")
    out["smoke"] = (("success", "가짜 데이터 시험 통과") if smoke == 0 else
                    ("failure", "시험 실패 — 비공개 기록 actions-logs 참고") if isinstance(smoke, int) else
                    ("error", "시험 결과 없음"))
    gate = res.get("gate")
    out["gate"] = (("success", "게이트 보고서 도구 시험 통과") if gate == 0 else
                   ("failure", "시험 실패 — 비공개 기록 actions-logs 참고") if isinstance(gate, int) else
                   ("error", "시험 결과 없음"))
    lv = res.get("level")
    code_n = res.get("engine_code")
    if not isinstance(code_n, int) or code_n < 0:
        out["level"] = ("error", "코드 경로 검사 결과 없음 — 자동 머지 금지")
    elif code_n > 0:
        out["level"] = ("failure", f"코드 {code_n}개 변경 — 코드는 공개 엔진 PR 로 (여기 코드는 실행에 안 쓰임)")
    elif lv == 0:
        out["level"] = ("success", "자동 머지 가능 (단계 판정 통과)")
    elif lv == 1:
        out["level"] = ("failure", "4단계 — 사용자 승인 뒤 머지" if res.get("level4") else "자동 머지 금지 — 사용자 승인 뒤 머지")
    else:
        out["level"] = ("error", "단계 판정 오류 — 자동 머지 금지")
    return out


def merge(judge_res: dict | None, tests_res: dict | None) -> dict | None:
    """judge 작업의 단계 판정 + test 작업의 시험 결과 → judge() 가 읽는 결과 하나.
    단계 판정(level·level4·engine_code)은 PR 쪽 파일을 실행하지 않은 judge 작업 것만 쓴다.
    test 작업 결과에 판정 칸이 있어도 무시한다 (PR 쪽 파일이 도는 작업이라 위조될 수 있음)."""
    if not judge_res:
        return None
    res = {k: judge_res.get(k) for k in ("level", "level4", "engine_code")}
    t = tests_res or {}
    res["smoke"], res["gate"] = t.get("smoke"), t.get("gate")
    return res


def _read(f: Path):
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    except (OSError, ValueError):
        return None


def cmd_report(work: Path) -> int:
    for t in json.loads((work / "todo.json").read_text()):
        n = t["number"]
        res = merge(_read(work / f"{n}.judge.json"), _read(work / f"{n}.tests.json"))
        states = judge(res)
        failed = (_read(work / f"{n}.tests.json") or {}).get("failed") or []
        for key, (state, desc) in states.items():
            if key in ("smoke", "gate") and state == "failure" and failed:   # test 작업은 실행 기록을 저장하지 않음
                desc = "실패: " + ", ".join(str(x) for x in failed[:3])
            set_status(t["sha"], key, state, desc)
        print(f"#{n} 상태 남김: {res}")
    return 0


PACK_KINDS = {"todo": None, "judge": "judge.json", "tests": "tests.json"}


def cmd_pack(work: Path, kind: str) -> int:
    """작업 사이에 넘길 결과를 한 줄 JSON 으로 출력 (GITHUB_OUTPUT 용). 숫자·종료 코드·시험 이름만 담긴다."""
    todo = json.loads((work / "todo.json").read_text())
    if kind == "todo":
        print(json.dumps(todo, separators=(",", ":")))
        return 0
    out = {str(t["number"]): _read(work / f"{t['number']}.{PACK_KINDS[kind]}") for t in todo}
    print(json.dumps(out, separators=(",", ":")))
    return 0


def cmd_unpack(work: Path, kind: str, text: str) -> int:
    """cmd_pack 의 출력을 다시 파일로. 형식이 틀리면 아무것도 안 쓴다 (→ 결과 없음 = error)."""
    try:
        data = json.loads(text or "null")
    except ValueError:
        print(f"{kind}: 형식 오류 — 쓰지 않음")
        return 0
    if kind == "todo":
        if isinstance(data, list) and all(isinstance(t, dict) and isinstance(t.get("number"), int)
                                          and re.fullmatch(r"[0-9a-f]{40}", str(t.get("sha", ""))) for t in data):
            (work / "todo.json").write_text(json.dumps(data), encoding="utf-8")
        else:
            print("todo: 형식 오류 — 쓰지 않음")
        return 0
    if not isinstance(data, dict):
        return 0
    for n, v in data.items():
        if re.fullmatch(r"\d+", n) and isinstance(v, dict):
            (work / f"{n}.{PACK_KINDS[kind]}").write_text(json.dumps(v), encoding="utf-8")
    return 0


def test_commands(path: Path = PR_TESTS) -> dict[str, list[str]]:
    import yaml
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    out = {}
    for job, key in (("smoke", "smoke"), ("gate-report", "gate")):
        cmds = [s["run"].strip() for s in jobs[job]["steps"] if isinstance(s.get("run"), str)
                and s["run"].strip().startswith("python")]
        bad = [c for c in cmds if not TEST_CMD.match(c)]
        if bad or not cmds:
            raise SystemExit(f"pr-tests.yml {job} 시험 명령 모양이 예상과 다름: {bad or '없음'}")
        out[key] = cmds
    return out


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    if argv[1] == "tests":
        key = argv[2] if len(argv) > 2 else "smoke"
        print("\n".join(test_commands()[key]))
        return 0
    work = Path(os.environ["WORK"])
    work.mkdir(parents=True, exist_ok=True)
    if argv[1] in ("pack", "unpack"):
        kind = argv[2] if len(argv) > 2 else ""
        if kind not in PACK_KINDS:
            print(f"{argv[1]}: 종류는 {sorted(PACK_KINDS)}")
            return 2
        return cmd_pack(work, kind) if argv[1] == "pack" else cmd_unpack(work, kind, os.environ.get("PACK", ""))
    return {"select": cmd_select, "pending": cmd_pending, "report": cmd_report}[argv[1]](work)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
