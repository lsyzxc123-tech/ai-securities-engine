#!/usr/bin/env python3
"""비공개 저장소(ai-securities) PR 을 공개 엔진에서 시험하는 도우미 (2026-12-03).

비공개 저장소 Actions 가 무료 한도 때문에 못 돌 때, 핵심 PR 의 필수 시험(smoke·auto-merge-ok·gate-report)을
여기서 돌리고 결과를 그 PR 의 커밋 상태(commit status)로 남긴다. 워크플로: .github/workflows/core-pr-tests.yml

명령 (출력은 tools/quiet.sh 로 비공개 기록에만 남는다):
  select   시험할 PR 을 골라 $WORK/todo.json, PR 본문 $WORK/<번호>.body 를 쓴다
  pending  고른 PR 의 커밋에 '시험 중' 상태를 남긴다
  report   $WORK/<번호>.result.json 을 읽어 상태 3개를 남긴다 (결과 파일이 없으면 error)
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


def cmd_report(work: Path) -> int:
    for t in json.loads((work / "todo.json").read_text()):
        f = work / f"{t['number']}.result.json"
        res = json.loads(f.read_text()) if f.exists() else None
        for key, (state, desc) in judge(res).items():
            set_status(t["sha"], key, state, desc)
        print(f"#{t['number']} 상태 남김: {res}")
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
    return {"select": cmd_select, "pending": cmd_pending, "report": cmd_report}[argv[1]](work)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
