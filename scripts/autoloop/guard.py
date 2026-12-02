"""점검관·연구원 준비 단계 — 실행 전에 매번 하는 일.

  1. 월 비용·Actions 사용 시간 갱신, 80% 경고, 100% 정지 (budget.py)
  2. 텔레그램 새 메시지 처리 (승인·거절·정지·아이디어) — 수신기가 꺼져 있어도 아이디어를 놓치지 않게
  3. 승인 대기 PR 이 있으면 승인 수신기 켜기, 없으면 끄기
  4. 오늘 실행할지 결정 → GITHUB_OUTPUT 에 run=true/false (연구원은 task=R-xxx 도)
사용법: python3 scripts/autoloop/guard.py inspector|researcher
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoloop import common as C  # noqa: E402


def out(**kv) -> None:
    p = os.environ.get("GITHUB_OUTPUT")
    for k, v in kv.items():
        print(f"{k}={v}")
        if p:
            with open(p, "a", encoding="utf-8") as f:
                f.write(f"{k}={v}\n")


def main() -> int:
    who = sys.argv[1]
    st = C.load_state()
    today = C.now_utc().astimezone(C.KST).strftime("%Y-%m-%d")
    if today < st.get("start_date", "2026-11-13"):
        # 시작일 전에는 아무것도 하지 않음 (게이트 ① 재확인 기간 11-06~11-12 에 끼어들지 않게)
        out(run="false", task="", review="false", full="false", reason=f"시작일 {st['start_date']} 전")
        return 0
    touched = {str(C.STATE)}
    try:
        from autoloop import budget
        budget.update(st)
    except Exception as e:
        C.log(st, f"비용 확인 실패: {type(e).__name__}: {e}")
    ok, why = C.active(st)
    if ok:
        try:
            from autoloop import listener
            touched |= set(listener.process(st))
        except Exception as e:
            C.log(st, f"텔레그램 처리 실패: {type(e).__name__}: {e}")
        ok, why = C.active(st)          # 방금 '정지' 를 받았을 수 있음
    C.workflow_enable("approval-listener.yml", bool(st["reports"]) and ok)

    why = why or C.paused(st, who)
    task = ""
    if not why and who == "inspector":
        wd = C.now_utc().astimezone(C.KST).isoweekday()   # 1=월 … 7=일
        if wd not in (2, 3, 4, 5, 6):
            why = "오늘은 점검 없는 날 (한국 화~토만 점검)"
    if not why and who == "researcher":
        from autoloop import research
        why, task = research.can_run(st)
        if not why:
            # 이번 실험의 비용 합계를 새로 시작 (앞서 중간에 끊긴 실행의 비용이 섞이지 않게. 그 비용은 비용 장부·월 예산에는 남음)
            st["research"]["current"] = {"exp": task, "cost_usd": 0.0}
    C.save_state(st)
    C.commit_push(sorted(touched), f"chore(autoloop): {who} 준비 (비용·명령 확인)")
    print(why or "실행")
    active_now = C.active(st)[0]
    full = C.now_utc().astimezone(C.KST).isoweekday() == 6   # 토요일: AI 정밀 점검
    out(run="false" if why else "true", task=task, review="true" if active_now else "false",
        full="true" if full else "false",
        reason=(why or "실행").replace("\n", " "))
    return 0


if __name__ == "__main__":
    sys.exit(main())
