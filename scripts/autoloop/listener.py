"""승인 수신기 — 텔레그램에서 사용자의 "승인 N" / "거절 N" / "정지" 만 처리한다.

규칙
  - 내 chat ID 에서, 내 계정(TELEGRAM_USER_ID, 없으면 chat ID)이 보낸 메시지만 처리. 나머지는 무시
  - 승인 N: 점검관이 보고한 PR 이고, 지금 PR 커밋이 보고 때 커밋과 같고, 그 커밋 검사가 통과이고,
            보호 파일·실전 자금 관련 변경이 없고, 보고 이후에 보낸 메시지일 때만 머지 (squash, 커밋 고정)
            연습 모드(mode != live)에서는 확인만 하고 머지하지 않음
  - 거절 N: PR 을 닫음
  - 2시간 넘게 지난 명령은 처리하지 않음 (수신기가 멈춰 있던 동안 쌓인 옛 명령)
  - 정지  : ops/autoloop.json enabled=false → 점검관·연구원·수신기 모두 멈춤 (되돌리기 감시는 계속)
  - 아이디어: … : docs/research_backlog.md 에 연구 과제로 추가
켜고 끄기: 승인 대기 PR 이 있을 때만 켜져 있다 (점검관·연구원이 승인 요청할 때 켬, 대기 PR 이 없으면 스스로 끔).
명령·아이디어 처리는 매일 점검관 준비 단계(guard.py)에서도 한다 (수신기가 꺼져 있어도 아이디어를 놓치지 않게).
"""
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoloop import common as C  # noqa: E402

STALE_HOURS = 2
CMD = re.compile(r"^\s*(승인|거절)\s*#?\s*(\d+)\s*$|^\s*(정지)\s*$")
IDEA = re.compile(r"^\s*아이디어\s*[:：]\s*(.+)$", re.S)
LISTENER = "approval-listener.yml"


def ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def approve(st: dict, n: int, sent: datetime) -> str:
    rep = st["reports"].get(str(n))
    if not rep:
        return f"PR #{n} 은 점검관이 승인 요청한 PR 이 아니에요 — 머지 안 함"
    if sent < ts(rep["reported_utc"]):
        return f"PR #{n} 보고 전에 보낸 메시지라 처리하지 않아요"
    pr = C.gh("GET", f"/pulls/{n}")
    labels = {x["name"] for x in pr.get("labels", [])}
    problems = []
    if pr.get("state") != "open":
        problems.append("PR 이 열려 있지 않음")
    if pr["head"]["sha"] != rep["sha"]:
        problems.append(f"보고 이후 커밋이 바뀜 ({rep['sha'][:7]} → {pr['head']['sha'][:7]})")
    if "autoloop" not in labels or "autoloop-manual" in labels:
        problems.append("자동 머지 대상 라벨이 아님")
    if not C.checks_passed(rep["sha"]):
        problems.append("검사 통과 기록 없음")
    prot, live = C.screen_changes(C.pr_files(n))
    if prot:
        problems.append("보호 파일 포함: " + ", ".join(prot[:3]))
    if live:
        problems.append("실전 자금 관련 변경: " + ", ".join(live[:3]))
    if problems:
        C.log(st, f"승인 {n} 거부: {problems}")
        return f"⛔ PR #{n} 머지 안 함 — " + "; ".join(problems)
    if st.get("mode") != "live":
        C.log(st, f"승인 {n}: 연습 모드라 머지 안 함 (조건은 모두 충족)")
        return f"🧪 연습 모드 — PR #{n} 은 머지 조건을 모두 충족했지만 머지하지 않아요"
    r = C.gh("PUT", f"/pulls/{n}/merge", {"sha": rep["sha"], "merge_method": "squash",
                                          "commit_title": f"{pr['title']} (#{n}, 텔레그램 승인)"})
    st["merged"].append({"pr": n, "merge_sha": r.get("sha"), "merged_utc": C.now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "status": "watch"})
    st["reports"].pop(str(n), None)
    C.log(st, f"승인 {n}: 머지 {str(r.get('sha'))[:7]} — 다음 일일 업무 결과 감시")
    return f"✅ PR #{n} 머지 완료 (커밋 {str(r.get('sha'))[:7]}). 다음 일일 업무가 실패하면 자동으로 되돌려요"


def reject(st: dict, n: int) -> str:
    if str(n) not in st["reports"]:
        return f"PR #{n} 은 승인 대기 목록에 없어요"
    C.gh("PATCH", f"/pulls/{n}", {"state": "closed"})
    C.gh("POST", f"/issues/{n}/comments", {"body": "텔레그램에서 거절되어 닫음."})
    st["reports"].pop(str(n), None)
    C.log(st, f"거절 {n}: PR 닫음")
    return f"🗑 PR #{n} 을 닫았어요"


def process(st: dict) -> list[str]:
    """텔레그램 새 메시지 처리. 바뀐 파일 경로 목록을 돌려준다 (상태 파일 포함)."""
    chat = str(os.environ["TELEGRAM_CHAT_ID"])
    user = str(os.environ.get("TELEGRAM_USER_ID") or chat)
    upd = C.tg("getUpdates", {"offset": int(st["last_update_id"]) + 1, "limit": 100, "timeout": 0,
                              "allowed_updates": '["message"]'}).get("result", [])
    touched = set()
    for u in upd:
        st["last_update_id"] = max(int(st["last_update_id"]), int(u["update_id"]))
        touched.add(str(C.STATE))
        if not st.get("enabled", True):   # 정지 뒤에 온 메시지는 읽기만 하고 처리하지 않음 (재개 후 옛 명령이 실행되지 않게)
            continue
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != chat or str(m.get("from", {}).get("id")) != user:
            continue
        text = m.get("text") or ""
        g, idea = CMD.match(text), IDEA.match(text)
        if not g and not idea:
            continue
        sent = datetime.fromtimestamp(int(m.get("date", 0)), timezone.utc)
        if (C.now_utc() - sent).total_seconds() > STALE_HOURS * 3600 and not idea:
            # 수신기가 멈춰 있던 동안 쌓인 옛 명령은 실행하지 않음 (아이디어는 늦게 받아도 추가)
            C.send(f"⌛ {STALE_HOURS}시간 넘게 지난 명령 \"{text[:20]}\" 은 처리하지 않았어요. 필요하면 다시 보내 주세요")
            continue
        try:
            if idea:
                from autoloop import backlog
                rid = backlog.add(idea.group(1).strip(), "사용자(텔레그램)")
                touched.add(str(backlog.PATH))
                C.log(st, f"아이디어 추가 {rid}")
                reply = f"💡 연구 과제 {rid} 로 추가했어요: {C.html_escape(idea.group(1).strip()[:80])}"
            elif g.group(3):
                st["enabled"] = False
                C.log(st, "정지 명령 수신")
                reply = "⏸ 자동 개발 루프(점검관·연구원·수신기)를 멈췄어요. 일일 운영은 그대로예요. 다시 켜려면 GitHub 에서 ops/autoloop.json 의 enabled 를 true 로 바꿔 주세요"
            elif g.group(1) == "승인":
                reply = approve(st, int(g.group(2)), sent)
            else:
                reply = reject(st, int(g.group(2)))
        except Exception as ex:
            reply = f"⚠️ 처리 중 오류 ({type(ex).__name__}: {ex}) — 아무것도 바꾸지 않았어요"
            C.log(st, f"명령 처리 오류: {ex}")
        C.send(reply)
    return sorted(touched)


def main() -> int:
    st = C.load_state()
    ok, why = C.active(st)
    touched = []
    if ok:
        touched = process(st)
    else:
        print(f"수신기 쉼: {why}")
    if touched:
        C.save_state(st)
        C.commit_push(touched, "chore(autoloop): 텔레그램 명령 처리")
    if not st["reports"] or not ok:   # 승인 대기 PR 이 없으면(또는 루프가 쉬는 중이면) 스스로 끔
        C.workflow_enable(LISTENER, False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
