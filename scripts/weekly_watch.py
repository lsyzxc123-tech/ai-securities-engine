"""주간 회의가 빠졌는지 감시 — 예약이 아예 안 오면 텔레그램으로 알린다 (2026-11-29, 사용자 지시 "더 좋아질 수 있는 점").

왜: 11-29(일) 21:00 KST 주간 진화 회의 예약이 22:49 KST 까지 오지 않았는데 알려 주는 장치가 없었다.
    #99·#100 의 가드는 '두 번 도는 것'만 막고 '안 도는 것'은 모른다.

방법 (새 예약·새 API 호출 없음): 이미 화~토 11:13 KST 에 도는 `일일 업무 지연 감시`(daily-watchdog.yml) 안에서
  회의 일지 제목 줄 `## YYYY-MM-DD <회의 이름>` 의 가장 최근 날짜를 본다. 8일 이상 지났으면(주 1회 회의가 한 번 빠짐) 알림.
  - 진화 회의(일요일) 가 빠지면 화요일 감시가 알림 (9일째). 개선 회의(토요일) 가 빠지면 다음 화요일 (10일째)
  - 빠진 상태가 이어지는 동안 감시가 돌 때마다(화~토 하루 1번) 알림 — 수동 1회로 회의를 열면 멈춤
  - 일지가 없거나 읽지 못해도 알림 (조용히 지나가지 않게)
알림만 한다. 실행·머지·장부는 건드리지 않는다.
"""
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

MAX_AGE_DAYS = 8   # 주 1회 회의: 마지막 기록이 8일 이상 전이면 한 번 빠진 것
MEETINGS = [
    ("reports/진화일지.md", "주간 진화 회의", "일요일 21:00 KST", "evolve.yml"),
    ("reports/개선일지.md", "주간 개선 회의", "토요일 11:00 KST", "improve.yml"),
]


STOPS_PATH = "ops/intentional_stops.json"   # 비공개 저장소: 결정 원장에 근거가 있는 의도적 정지 목록 (아래 intentional_stops)
DECISION_RE = re.compile(r"^D-\d{8}-\d{2}$")


def intentional_stops(root: Path, today: date) -> dict[str, str]:
    """{워크플로 파일: 결정 id} — 결정 원장 id 가 있고 확인 기한(review_by)이 안 지난 의도적 정지만.
    파일이 없거나 못 읽거나 형식이 틀리면 빈 목록 = 지금처럼 경보를 낸다 (조용히 지나가지 않게)."""
    try:
        data = json.loads((root / STOPS_PATH).read_text(encoding="utf-8"))
        items = data["stops"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    out: dict[str, str] = {}
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        wf, dec, by = it.get("workflow"), it.get("decision"), it.get("review_by")
        if not isinstance(wf, str) or not isinstance(dec, str) or not DECISION_RE.match(dec):
            continue
        try:
            if by is not None and today > date.fromisoformat(str(by)):
                continue                         # 확인 기한이 지났으면 다시 알린다
        except ValueError:
            continue
        out[wf] = dec
    return out


def last_meeting(journal: str, title: str, today: date) -> date | None:
    """일지에서 오늘 이전(오늘 포함) 가장 최근 회의 날짜."""
    best = None
    for m in re.finditer(rf"^## (\d{{4}}-\d{{2}}-\d{{2}}) {re.escape(title)}\s*$", journal, re.M):
        try:
            d = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if d <= today and (best is None or d > best):
            best = d
    return best


def missing(root: Path, today: date) -> list[str]:
    """빠진 회의 설명 목록 (없으면 빈 목록)."""
    out = []
    stops = intentional_stops(root, today)
    for rel, title, when, wf in MEETINGS:
        if wf in stops:
            print(f"{title}: 의도적 정지({stops[wf]}) — 알림 건너뜀 · {wf}")
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except OSError:
            out.append(f"{title}: 일지 {rel} 를 읽지 못함 — 예약({when}) 확인 필요 · {wf}")
            continue
        last = last_meeting(text, title, today)
        if last is None:
            out.append(f"{title}: 일지에 기록 없음 — 예약({when}) 확인 필요 · {wf}")
        elif (today - last).days >= MAX_AGE_DAYS:
            out.append(f"{title}: 마지막 기록 {last} ({(today - last).days}일 전) — 예약({when})이 빠진 것으로 보임 · {wf}")
    return out


def main() -> int:
    today = datetime.now(timezone.utc).date()   # 일지 날짜는 실행기 UTC 날짜
    miss = missing(Path("."), today)
    if not miss:
        print(f"주간 회의 기록 정상 ({today} UTC 기준 최근 {MAX_AGE_DAYS}일 안에 모두 있음) — 알림 없음")
        return 0
    msg = "⏰ <b>주간 회의가 빠졌어요</b>\n" + "\n".join(f"· {m}" for m in miss) + \
          "\nGitHub 예약 지연·누락일 수 있어요. Actions 에서 수동 1회 실행을 검토하세요."
    print(msg)
    try:
        sys.path.insert(0, str(Path(__file__).parent))
        import notify
        notify.send(msg)
    except Exception as ex:   # 알림 실패는 로그로만 (감시 작업을 실패로 만들지 않음)
        print(f"::warning::텔레그램 알림 실패 ({type(ex).__name__}: {ex})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
