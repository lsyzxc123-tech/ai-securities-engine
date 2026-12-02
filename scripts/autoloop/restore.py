"""AI 단계 직후: 허용된 경로 밖의 변경을 모두 되돌린다 (상태 파일·경보 기준값·장부·보호 파일을 AI 가 못 바꾸게).

사용법: python3 scripts/autoloop/restore.py <허용 경로 정규식> [...]
"""
import re
import subprocess
import sys


def main() -> int:
    allow = [re.compile(a) for a in sys.argv[1:]]
    raw = subprocess.run(["git", "status", "--porcelain", "-z", "--untracked-files=all"],
                         capture_output=True, text=True, check=True).stdout
    parts, i, undone = raw.split("\0"), 0, []
    while i < len(parts):
        ent = parts[i]
        i += 1
        if len(ent) < 4:
            continue
        st, path = ent[:2], ent[3:]
        if "R" in st or "C" in st:
            i += 1
        if any(a.search(path) for a in allow):
            continue
        if st == "??":
            subprocess.run(["rm", "-rf", "--", path])
        else:
            subprocess.run(["git", "checkout", "-q", "HEAD", "--", path])
        undone.append(path)
    print("허용 밖 변경 되돌림: " + (", ".join(undone[:20]) if undone else "없음"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
