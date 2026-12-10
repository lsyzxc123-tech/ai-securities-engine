"""비공개 PR 시험 전 경로 검사 (2026-12-11 보안 수정). 공개 엔진 main 코드만 실행된다 — PR 쪽 파일은 읽기만.

시험 단계는 PR 쪽 파일 위에서 엔진 시험(python tests/X.py)을 돌린다. 이때 PR 이 넣은 파일이 파이썬 모듈로 읽히거나
(.py·.pyc·.so·__pycache__·.pth 등) 링크로 다른 곳을 가리키면 PR 코드가 실행되고, 같은 작업의 뒤 단계 토큰까지 닿는다.
그래서 시험을 돌리기 전에 아래를 보고 하나라도 걸리면 시험을 돌리지 않는다 (자동 머지 금지, 결과 없음 = error).

- 바뀐 파일: 자료 확장자 허용 목록(ALLOWED)에 없는 것은 전부 걸림 (어느 폴더든). 지운 파일은 상관없음.
- 트리 전체: 실행될 수 있는 파일(DENY_TREE)·링크(모드 120000)·루트의 .py·.engine 이 하나라도 있으면 걸림.
- 파일 이름은 -z·core.quotepath=false 로 받는다 (한글·줄바꿈 이름이 따옴표로 바뀌어 검사를 빠져나가지 않게).

사용: python3 -I core_pr_paths.py <repo> <base> <head>  → 걸린 경로를 한 줄씩 출력, 종료 코드 0. git 실패면 종료 코드 2.
"""
import re
import subprocess
import sys

ALLOWED = re.compile(r"\.(md|txt|csv|tsv|json|jsonl|ya?ml|xlsx|html|css|js|svg|png|jpe?g|gif|pdf)$", re.I)
DENY_TREE = re.compile(
    r"\.(py[cow]|pth|so|dylib|dll)$|(^|/)__pycache__(/|$)|^[^/]+\.py$|^\.engine(/|$)|(^|/)(site|user)customize\.py$",
    re.I)


def _git(repo: str, *args: str) -> bytes:
    return subprocess.run(["git", "-C", repo, "-c", "core.quotepath=false", *args],
                          check=True, capture_output=True).stdout


# 허용 확장자라도 실행 환경을 바꾸는 경로 (설치 목록·워크플로·엔진 폴더)
DENY_CHANGED = re.compile(r"^\.github/|(^|/)requirements[^/]*\.txt$|^\.engine(/|$)|^tests/[^/]+\.py/", re.I)


def bad_changed(entries: list[tuple[str, str]]) -> list[str]:
    """entries = (상태, 경로). 지운 파일(D)은 실행될 수 없으니 빼고, 허용 확장자가 아니거나 금지 경로면 걸림."""
    return [p for st, p in entries if not st.startswith("D") and (not ALLOWED.search(p) or DENY_CHANGED.search(p))]


def bad_tree(entries: list[tuple[str, str]]) -> list[str]:
    """entries = (모드, 경로). 링크(120000)·하위 모듈(160000)·실행될 수 있는 파일은 걸림."""
    return [p for mode, p in entries if mode in ("120000", "160000") or DENY_TREE.search(p)]


def parse_diff(raw: bytes) -> list[tuple[str, str]]:
    parts = raw.decode("utf-8", "replace").split("\0")
    out, i = [], 0
    while i < len(parts) - 1:
        st = parts[i]
        if not st:
            i += 1
            continue
        if st[0] in "RC":   # 이름 변경·복사: 옛 이름, 새 이름 둘 다 본다
            out += [(st, parts[i + 1]), (st, parts[i + 2])]
            i += 3
        else:
            out.append((st, parts[i + 1]))
            i += 2
    return out


def parse_tree(raw: bytes) -> list[tuple[str, str]]:
    out = []
    for rec in raw.decode("utf-8", "replace").split("\0"):
        if rec:
            meta, path = rec.split("\t", 1)
            out.append((meta.split()[0], path))
    return out


def main(argv: list[str]) -> int:
    repo, base, head = argv[1:4]
    try:
        diff = parse_diff(_git(repo, "diff", "--name-status", "-z", "--no-renames", f"{base}...{head}"))
        tree = parse_tree(_git(repo, "ls-tree", "-r", "-z", head))
    except Exception:
        return 2
    for p in sorted(set(bad_changed(diff) + bad_tree(tree))):
        print(p.replace("\n", "\\n"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
