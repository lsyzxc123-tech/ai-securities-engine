"""자동 되돌리기 — 텔레그램 승인으로 머지된 변경 뒤 첫 '일일 업무'가 실패하면 그 머지를 되돌린다.

원인이 머지와 무관해 보여도(예: 데이터 제공처 장애) 보수적으로 되돌린다 (사용자 승인 규칙).
정지 상태여도 동작한다 (안전장치).
환경변수: RUN_CONCLUSION, RUN_CREATED_AT, RUN_URL (workflow_run 이벤트 값)
"""
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoloop import common as C  # noqa: E402


def ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def main() -> int:
    st = C.load_state()
    concl, created, url = os.environ["RUN_CONCLUSION"], ts(os.environ["RUN_CREATED_AT"]), os.environ.get("RUN_URL", "")
    watch = [m for m in st["merged"] if m.get("status") == "watch" and ts(m["merged_utc"]) < created]
    if not watch:
        print("감시 중인 자동 머지 없음")
        return 0
    msgs = []
    for m in watch:
        if concl == "success":
            m["status"] = "verified"
            C.log(st, f"PR #{m['pr']} 머지 후 첫 일일 업무 성공 — 유지")
            continue
        sha = m["merge_sha"]
        r = subprocess.run(["git", "revert", "--no-edit", sha], capture_output=True, text=True)
        if r.returncode != 0:
            subprocess.run(["git", "revert", "--abort"])
            m["status"] = "revert_failed"
            C.log(st, f"PR #{m['pr']} 되돌리기 실패 (충돌): {r.stderr.strip()[-200:]}")
            msgs.append(f"🚨 PR #{m['pr']} 머지 후 일일 업무가 실패했는데 자동 되돌리기가 충돌로 안 됐어요. "
                        f"GitHub 에서 직접 되돌려 주세요 (커밋 {sha[:7]})")
            continue
        m["status"] = "reverted"
        C.log(st, f"PR #{m['pr']} 머지 후 첫 일일 업무 {concl} — 되돌림")
        msgs.append(f"↩️ PR #{m['pr']} 머지 후 첫 일일 업무가 <b>{C.html_escape(concl)}</b> 로 끝나 자동으로 되돌렸어요 "
                    f"(커밋 {sha[:7]}). 실행 기록: {url}")
    if any(m["status"] == "reverted" for m in watch):
        C.sh("git", "config", "user.name", "autoloop-bot")
        C.sh("git", "config", "user.email", "autoloop-bot@users.noreply.github.com")
        for i in range(5):
            if subprocess.run(["git", "pull", "-q", "--rebase", "origin", "main"]).returncode == 0 and \
                    subprocess.run(["git", "push", "-q", "origin", "HEAD:main"]).returncode == 0:
                break
        else:
            raise RuntimeError("되돌리기 커밋 저장 실패")
    C.save_state(st)
    C.commit_push([str(C.STATE)], "chore(autoloop): 자동 머지 결과 감시")
    for x in msgs:
        C.send(x)
    return 0


if __name__ == "__main__":
    sys.exit(main())
