"""대시보드 게시 스크립트 시험. 실행: python tests/publish_dashboard_test.py

로컬 임시 저장소만 쓴다(네트워크·토큰·실제 저장소 없음). 확인할 것:
 1) 강제 푸시 없이 올라가고 기록이 이어진다  2) 강제 푸시를 막는 저장소에서도 성공한다
 3) 푸시 직전에 다른 게시가 끼어들면 최신 상태 위에 다시 올린다  4) 더 새 게시가 이미 있으면 덮어쓰지 않는다
 5) 같은 내용이면 커밋을 만들지 않는다  6) 스크립트에 -f/--force 가 없다
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "publish_dashboard.sh"
ok = 0


def check(name, cond, info=""):
    global ok
    if not cond:
        print(f"실패: {name} {info}")
        sys.exit(1)
    ok += 1
    print(f"통과: {name}")


def sh(*a, cwd=None, env=None, check_rc=True):
    r = subprocess.run(a, cwd=cwd, env=env, capture_output=True, text=True)
    if check_rc and r.returncode:
        raise RuntimeError(f"{a} -> {r.stderr}")
    return r


tmp = Path(tempfile.mkdtemp(prefix="pub-"))
remote = tmp / "remote.git"
sh("git", "init", "-q", "--bare", "-b", "main", str(remote))
# 저장소 규칙 흉내: main 에 비-fast-forward 푸시 거부
(remote / "hooks").mkdir(exist_ok=True)
hook = remote / "hooks" / "pre-receive"
hook.write_text('#!/bin/sh\nwhile read old new ref; do\n  [ "$old" = 0000000000000000000000000000000000000000 ] && continue\n'
                '  git merge-base --is-ancestor "$old" "$new" || { echo "GH013 non-fast-forward"; exit 1; }\ndone\n')
hook.chmod(0o755)

# 옛 방식(고아 커밋)으로 올라가 있던 저장소 상태
seed = tmp / "seed"
sh("git", "init", "-q", "-b", "main", str(seed))
(seed / "index.html").write_text("old")
sh("git", "-C", str(seed), "add", "-A")
sh("git", "-C", str(seed), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "옛 게시", "--date=2020-01-01T00:00:00")
sh("git", "-C", str(seed), "push", "-q", str(remote), "main")

work = tmp / "work"
(work / "firm").mkdir(parents=True)
(work / "firm" / "dashboard.yaml").write_text("dashboard_repo: x\n")
(work / "site").mkdir()
env = {**os.environ, "DASHBOARD_REMOTE_URL": str(remote), "GITHUB_REPOSITORY_OWNER": "o"}


def publish(html):
    (work / "site" / "index.html").write_text(html)
    return sh("bash", str(SCRIPT), cwd=work, env=env, check_rc=False)


def log():
    return sh("git", "--git-dir", str(remote), "log", "--format=%s", "main").stdout.split("\n")[:-1]


def content():
    return sh("git", "--git-dir", str(remote), "show", "main:index.html").stdout


r = publish("v1")
check("강제 푸시 금지 저장소에 게시 성공", r.returncode == 0 and "게시 완료" in r.stdout, r.stdout + r.stderr)
check("내용 교체", content() == "v1")
check("기록 이어짐(옛 커밋 보존)", len(log()) == 2 and log()[-1] == "옛 게시", log())

r = publish("v1")
check("같은 내용은 커밋 없음", "변화 없음" in r.stdout and len(log()) == 2, r.stdout)

# 3) 푸시 직전 끼어들기: 스크립트가 받아 간 뒤 다른 실행이 올리도록 pre-receive 를 한 번만 속임
inter = tmp / "inter"
sh("git", "clone", "-q", str(remote), str(inter))
# 첫 푸시를 거부시키려면 실제로 끼어든 커밋이 필요 → 시험용 래퍼로 clone 직후 끼어든다
wrapper = tmp / "gitwrap" / "git"
wrapper.parent.mkdir()
wrapper.write_text(f'#!/bin/sh\nreal=$(PATH=${{PATH#{wrapper.parent}:}} command -v git)\nif [ "$1" = push ] && [ ! -e "{tmp}/done" ]; then\n'
                   f'  touch "{tmp}/done"; (cd "{inter}" && git pull -q origin main && echo mid > mid.txt && git add -A && '
                   f'GIT_COMMITTER_DATE=2020-06-01T00:00:00 git -c user.name=t -c user.email=t@t commit -qm 끼어든게시 && "$real" push -q origin main)\nfi\nexec "$real" "$@"\n')
wrapper.chmod(0o755)
env2 = {**env, "PATH": f"{wrapper.parent}:{os.environ['PATH']}"}
(work / "site" / "index.html").write_text("v2")
r = sh("bash", str(SCRIPT), cwd=work, env={**env2, "PUBLISH_RETRY_SLEEP": "0"}, check_rc=False)
check("끼어들기 뒤 재시도로 성공", r.returncode == 0 and "게시 완료" in r.stdout, r.stdout + r.stderr)
check("끼어든 기록 보존", "끼어든게시" in log(), log())
check("최종 내용은 이 실행 것", content() == "v2")

# 4) 더 새 게시가 이미 있으면 건너뜀(원격 최신 커밋 시각이 이 실행 시작보다 뒤)
fut = tmp / "fut"
sh("git", "clone", "-q", str(remote), str(fut))
(fut / "index.html").write_text("newer")
sh("git", "-C", str(fut), "add", "-A")
e = {**os.environ, "GIT_COMMITTER_DATE": "2099-01-01T00:00:00", "GIT_AUTHOR_DATE": "2099-01-01T00:00:00"}
sh("git", "-C", str(fut), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "더새게시", env=e)
sh("git", "-C", str(fut), "push", "-q", "origin", "main")
r = publish("stale")
check("더 새 게시가 있으면 덮어쓰지 않음", r.returncode == 0 and "건너뜀" in r.stdout and content() == "newer", r.stdout + r.stderr)

body = SCRIPT.read_text()
check("스크립트에 강제 푸시 없음", "push -q -f" not in body and "--force" not in body and "push -f" not in body)
print(f"모두 통과 ({ok}개)")
