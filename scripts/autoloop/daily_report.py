"""매일 점검 메시지 — AI 를 부르지 않은 날(이상 없음)과 AI 가 실패한 날에 보낸다.
보낸 시각을 ops/autoloop.json daily_check.sent 에 남긴다 (다음 날 '점검 누락' 확인용).

사용법: python3 scripts/autoloop/daily_report.py clean|fallback <rules_check 결과 json>
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoloop import common as C  # noqa: E402


def anomaly_lines(res: dict, limit: int = 8) -> list[str]:
    a = res.get("anomalies", [])
    lines = [f"· [{C.html_escape(x['kind'])}] {C.html_escape(x['title'])} — {C.html_escape(x['detail'][:160])}" for x in a[:limit]]
    if len(a) > limit:
        lines.append(f"· … 외 {len(a) - limit}건")
    return lines


def mark_sent(st: dict) -> None:
    now = C.now_utc().astimezone(C.KST)
    sent = st.setdefault("daily_check", {}).setdefault("sent", {})
    sent[now.strftime("%Y-%m-%d")] = now.strftime("%Y-%m-%dT%H:%M")
    for d in sorted(sent)[:-30]:
        sent.pop(d)


def main() -> int:
    mode = sys.argv[1]
    res = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")) if Path(sys.argv[2]).exists() else {}
    st = C.load_state()
    day = C.now_utc().astimezone(C.KST).strftime("%m-%d")
    if mode == "clean":
        msg = [f"✅ 매일 점검 {day}: 이상 없음 (프로그램 점검 {len(res.get('checked', []))}개 항목, AI 호출 없음)"]
    else:
        msg = [f"⚠️ 매일 점검 {day}: AI 분석이 실패했어요. 프로그램 점검 결과만 보내요"] + anomaly_lines(res)
    C.send("\n".join(msg))
    mark_sent(st)
    C.log(st, f"매일 점검 메시지 ({mode})")
    C.save_state(st)
    C.commit_push([str(C.STATE)], "chore(autoloop): 매일 점검 기록")
    return 0


if __name__ == "__main__":
    sys.exit(main())
