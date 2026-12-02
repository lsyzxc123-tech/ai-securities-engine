"""주간 회의 중복 실행 막기 시험 — 파일·인터넷 안 건드림. 사용: python3 tests/weekly_guard_test.py"""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import weekly_guard as W  # noqa: E402

J = "# 개선일지\n\n최신 기록이 위에 옵니다.\n\n## 2026-11-28 주간 개선 회의\n\n- 결정\n\n## 2026-11-21 주간 개선 회의\n"
fails = []


def check(name, got, want):
    ok = got == want
    print(f"{'통과' if ok else '실패'} | {name}")
    if not ok:
        fails.append(name)


check("수동 실행 뒤 같은 날 늦은 예약 → 건너뜀", W.should_skip(J, "주간 개선 회의", date(2026, 11, 28), "schedule")[0], True)
check("같은 주 일요일에 온 늦은 예약 → 건너뜀", W.should_skip(J, "주간 개선 회의", date(2026, 11, 29), "schedule")[0], True)
check("다음 주 예약 → 실행", W.should_skip(J, "주간 개선 회의", date(2026, 12, 5), "schedule")[0], False)
check("수동 실행은 같은 주라도 항상 실행", W.should_skip(J, "주간 개선 회의", date(2026, 11, 28), "workflow_dispatch")[0], False)
check("일지 없음 → 실행 (안전 쪽)", W.should_skip("", "주간 개선 회의", date(2026, 11, 28), "schedule")[0], False)
check("다른 회의 이름은 안 셈", W.should_skip(J, "주간 진화 회의", date(2026, 11, 28), "schedule")[0], False)
check("지난주 기록만 있으면 실행", W.should_skip(J.replace("## 2026-11-28 주간 개선 회의", ""), "주간 개선 회의",
                                           date(2026, 11, 28), "schedule")[0], False)
check("실제 개선일지로도 읽힘 (11-21 주 = 건너뜀)", W.should_skip(
    (Path(__file__).resolve().parents[1] / "reports" / "개선일지.md").read_text(encoding="utf-8"),
    "주간 개선 회의", date(2026, 11, 22), "schedule")[0], True)

print("\n모두 통과" if not fails else f"\n실패 {len(fails)}건: {fails}")
sys.exit(1 if fails else 0)
