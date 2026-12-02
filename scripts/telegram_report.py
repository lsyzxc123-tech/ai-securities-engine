"""Claude 예약 작업의 보고를 텔레그램으로 보낸다 (docs/자동운영_진화루프_2026-11-24.md 6절).

예약 작업이 reports/텔레그램/YYYY-MM-DD-HHMM.md 를 main 에 올리면 '텔레그램 보고' 워크플로가 이 스크립트를 돌린다.
  python3 scripts/telegram_report.py <파일>...   각 파일 내용을 한 메시지로 (4000자에서 자름)
첫 줄은 굵게. 내용은 HTML 이스케이프 (태그 해석 안 함).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import notify  # noqa: E402


def render(text: str) -> str:
    lines = text.strip().splitlines() or [""]
    head = notify.e(lines[0].lstrip("# ").strip())
    body = "\n".join(notify.e(x) for x in lines[1:])
    return f"<b>{head}</b>" + (f"\n{body}" if body else "")


def main(paths: list[str]) -> int:
    sent = 0
    for p in paths:
        f = Path(p)
        if not f.is_file() or f.suffix != ".md":
            continue
        notify.send(render(f.read_text(encoding="utf-8"))[:4000])
        print(f"보냄: {f}")
        sent += 1
    print(f"{sent}건 보냄")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
