"""주간 회의 중복 실행 막기 시험 — 파일·인터넷 안 건드림. 사용: python3 tests/weekly_guard_test.py"""
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import weekly_guard as W  # noqa: E402
import json
import tempfile
import weekly_watch as WW  # noqa: E402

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

check("실제 진화일지로도 읽힘 (11-22 주 = 건너뜀)", W.should_skip(
    (Path(__file__).resolve().parents[1] / "reports" / "진화일지.md").read_text(encoding="utf-8"),
    "주간 진화 회의", date(2026, 11, 22), "schedule")[0], True)
# 실제 일지는 계속 늘어나므로 11-22 뒤 기록은 빼고 본다 (11-29 회의가 쓰인 뒤에도 같은 결과)
_evo = re.sub(r"^## 2026-(11-(2[3-9]|30)|12-\d\d) .*$", "",
              (Path(__file__).resolve().parents[1] / "reports" / "진화일지.md").read_text(encoding="utf-8"), flags=re.M)
check("진화일지: 다음 주 일요일 예약은 실행", W.should_skip(_evo, "주간 진화 회의", date(2026, 11, 29), "schedule")[0], False)

E = "# 진화일지\n\n최신 기록이 위에 옵니다.\n\n## 2026-11-29 주간 진화 회의\n"
check("주 경계: 일요일(11-29) 회의 뒤 월요일(11-30 UTC)에 온 늦은 예약 → 건너뜀 (ISO 주로는 못 막던 경우)",
      W.should_skip(E, "주간 진화 회의", date(2026, 11, 30), "schedule")[0], True)
check("주 경계: 월요일(11-30)에 늦게 돈 회의가 있어도 그 주 일요일(12-06) 정기 회의는 실행 (ISO 주로는 건너뛰던 경우)",
      W.should_skip(E.replace("2026-11-29", "2026-11-30"), "주간 진화 회의", date(2026, 12, 6), "schedule")[0], False)
check("4일째(3일 전 기록)는 건너뜀, 5일째(4일 전 기록)는 실행",
      (W.should_skip(J, "주간 개선 회의", date(2026, 12, 1), "schedule")[0], W.should_skip(J, "주간 개선 회의", date(2026, 12, 2), "schedule")[0]), (True, False))
check("미래 날짜 기록은 무시 → 실행", W.should_skip(J, "주간 개선 회의", date(2026, 11, 27), "schedule")[0], False)

# ── 주간 회의 감시: 결정 근거가 있는 의도적 정지만 알림에서 뺀다 (weekly_watch.py) ──
TODAY = date(2027, 1, 1)
OLD = "## 2026-12-05 주간 개선 회의\n\n## 2026-12-06 주간 진화 회의\n"


def root(stops=None, raw=None):
    d = Path(tempfile.mkdtemp())
    (d / "reports").mkdir()
    (d / "reports/개선일지.md").write_text(OLD, encoding="utf-8")
    (d / "reports/진화일지.md").write_text(OLD, encoding="utf-8")
    if stops is not None or raw is not None:
        (d / "ops").mkdir()
        (d / WW.STOPS_PATH).write_text(raw if raw is not None else json.dumps({"stops": stops}), encoding="utf-8")
    return d


def names(r):
    return [m.split(":")[0] for m in WW.missing(r, TODAY)]


ok = {"workflow": "improve.yml", "decision": "D-20261211-05", "review_by": "2027-01-09"}
check("목록 없음: 개선 회의 경보 포함", "주간 개선 회의" in names(root()), True)
check("결정 id 있는 정지 → 개선 회의만 빠짐", "주간 개선 회의" in names(root([ok])), False)
check("진화 회의는 영향 없음", "주간 진화 회의" in names(root([ok])), True)
check("결정 id 없음 → 경보", "주간 개선 회의" in names(root([{"workflow": "improve.yml"}])), True)
check("결정 id 모양 틀림 → 경보", "주간 개선 회의" in names(root([{**ok, "decision": "아무거나"}])), True)
check("확인 기한 지남 → 다시 경보", "주간 개선 회의" in names(root([{**ok, "review_by": "2026-12-31"}])), True)
check("기한 형식 틀림 → 경보", "주간 개선 회의" in names(root([{**ok, "review_by": "내일"}])), True)
check("파일이 깨짐 → 경보", "주간 개선 회의" in names(root(raw="{깨짐")), True)
check("최상위 형식 틀림 → 경보", "주간 개선 회의" in names(root(raw="[]")), True)
check("엉뚱한 워크플로 이름 → 경보", "주간 개선 회의" in names(root([{**ok, "workflow": "evolve.yml"}])), True)

print("\n모두 통과" if not fails else f"\n실패 {len(fails)}건: {fails}")
sys.exit(1 if fails else 0)
