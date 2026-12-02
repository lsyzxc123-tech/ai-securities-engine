"""텔레그램 알림 (금융개발자 부서) — 휴대폰으로 상태를 알려 준다.

사용법
  python scripts/notify.py daily                       아침 요약 (일일 업무 끝에 자동)
  python scripts/notify.py failure "<워크플로>" "<링크>"  실패 경보 (워크플로 실패 시 자동)
  python scripts/notify.py weekly improve|evolve       주간 회의 결과 (회의 끝나면 자동)
  python scripts/notify.py test                        연결 시험 — 내 채팅 번호(chat id)를 찾아 시험 메시지 전송

필요한 비밀값: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (test는 토큰만 있어도 됨)
알림 실패가 다른 작업을 막지 않도록, 이 스크립트는 항상 정상 종료한다.
"""
import html
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

KST = timezone(timedelta(hours=9))
DASH_URL = "https://{owner}.github.io/{repo}/"
API = "https://api.telegram.org/bot{token}/{method}"
DEPT_REPOS = ["earnings-ai", "chart-ai", "swing-lab"]


def tg(method: str, params: dict) -> dict:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN 없음")
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(API.format(token=token, method=method), data=data, timeout=20) as r:
        return json.loads(r.read())


def send(text: str, chat_id: str | None = None) -> None:
    cid = chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")
    if not cid:
        raise RuntimeError("TELEGRAM_CHAT_ID 없음 — '텔레그램 연결 시험'을 먼저 실행하세요")
    tg("sendMessage", {"chat_id": cid, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": "true"})


def e(x) -> str:  # 텔레그램 HTML용 (따옴표는 그대로 둠)
    return html.escape(str(x), quote=False)


def dash_link() -> str:
    try:
        import yaml
        cfg = yaml.safe_load(Path("firm/dashboard.yaml").read_text(encoding="utf-8"))
        owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
        return DASH_URL.format(owner=owner, repo=cfg["dashboard_repo"]) if owner else ""
    except Exception:
        return ""


def pct(v, d=2):
    return "–" if v is None else f"{v:+.{d}f}%"


# ---------- 아침 요약 ----------
def dept_failures() -> list[str]:
    """세 부서 저장소에서 최근 26시간 안에 실패한 실행."""
    from dashboard import gh_get, parse_ts
    owner, token = os.environ.get("GITHUB_REPOSITORY_OWNER", ""), os.environ.get("DEPT_READ_TOKEN", "")
    if not owner or not token:
        return []
    since = datetime.now(timezone.utc) - timedelta(hours=26)
    out = []
    for repo in DEPT_REPOS:
        try:
            q = urllib.parse.urlencode({"per_page": 30, "created": f">={since:%Y-%m-%dT%H:%M:%SZ}"})
            runs = gh_get(f"https://api.github.com/repos/{owner}/{repo}/actions/runs?{q}", token).get("workflow_runs", [])
        except Exception:
            continue
        for r in runs:
            if r.get("conclusion") in ("failure", "timed_out", "startup_failure"):
                t = parse_ts(r.get("created_at"))
                out.append(f"{repo} '{r.get('name')}' ({t.astimezone(KST):%m-%d %H:%M})" if t else f"{repo} '{r.get('name')}'")
    return out


def daily_text() -> str:
    import dashboard as D
    now = datetime.now(KST)
    lines = [f"🏦 <b>AI 증권사 · {now:%m-%d} 아침 요약</b>"]

    st_p = Path("ledger/gate_state.json")
    st = json.loads(st_p.read_text(encoding="utf-8")) if st_p.exists() else {}
    try:   # 시세 신선도 (2026-11-29): 오늘 '시세 없음'·'판정 늦음' 이 기록됐으면 맨 위에
        import freshness as FR
        fl = FR.today_line()
    except Exception:
        fl = None
    if fl:
        lines.insert(1, fl)
    if st.get("halted"):
        lines.insert(1, "🚨 <b>킬스위치 발동 — 신규 진입 중단</b>\n" + "\n".join(f"· {e(x)}" for x in st.get("reasons", [])))

    tickets = sorted(Path("desk/tickets").glob("*.csv"))
    if tickets:
        import pandas as pd
        t = pd.read_csv(tickets[-1])
        ok = t[t["decision"] == "통과"]["ticker"].tolist()
        no = len(t) - len(ok)
        lines.append(f"\n<b>게이트</b> ({e(tickets[-1].stem[5:])} 신호) 티켓 {len(t)}건 → 통과 {len(ok)}"
                     + (f" ({e(', '.join(ok[:6]))}{'…' if len(ok) > 6 else ''})" if ok else "") + f" / 거절 {no}")
    if st:
        tot = f", 총 {pct(st.get('account_ret_pct'))} vs SPY {pct(st.get('spy_ret_pct'))}" if st.get("account_ret_pct") is not None else ""
        lines.append(f"가상 계좌 ${st.get('equity', 0):,.0f} (오늘 {pct(st.get('day_pct'))}{tot}, 고점 대비 {pct(st.get('dd_pct'))})"
                     + ("" if st.get("halted") else " · 킬스위치 정상"))
        pf = st.get("perf") or {}
        if pf.get("days"):
            a, s = pf.get("account") or {}, pf.get("spy") or {}
            lines.append(f"시작 이후 {pf['days']}거래일: 총 수익률 {pct(a.get('total_ret_pct'))} (SPY {pct(s.get('total_ret_pct'))})"
                         f" · CAGR {pct(a.get('cagr_pct'), 1)} (SPY {pct(s.get('cagr_pct'), 1)}){' 참고·기간 짧음' if pf.get('cagr_short') else ''}"
                         f" · MDD {pct(a.get('mdd_pct'))} (SPY {pct(s.get('mdd_pct'))})")

    try:
        lag = D.desk_lag()
    except Exception:
        lag = None
    if lag and lag.get("used"):
        lines.append(f"⚠️ 오늘 애널리스트 추천 없음 → 게이트가 {e(lag['used'][5:])} 추천으로 판정 ({e(lag['signal'][5:])} 신호)")
    elif lag:
        lines.append(f"⚠️ 애널리스트 추천 없음 → 게이트가 {e(lag['only'])} 후보만으로 판정 ({e(lag['signal'][5:])} 신호)")

    miss = st.get("px_missing") or []
    if miss:
        lines.append("⚠️ <b>시세 못 받은 보유 종목</b>: " + e(", ".join(
            f"{m['ticker']}({(m.get('asof') or '')[5:] or m.get('basis') or '직전 값'})" for m in miss))
            + " — 직전 확정 종가로 평가함. 다음 실행에서 시세가 오면 자동으로 다시 계산")

    rg = st.get("regime") or {}
    if rg.get("label"):
        icon = {"normal": "📈", "caution": "⚠️", "block": "🛑"}.get(rg.get("state"), "·")
        lines.append(f"{icon} 시장 국면: {e(rg['label'])}")

    perf = D.performance()
    if isinstance(perf, dict) and "depts" in perf:
        stale = [f"{r['label']} {r['stale_days']}거래일" for r in perf["depts"] if r.get("is_stale")]
        if stale:
            lines.append("\n⚠️ <b>신호 멈춤</b>: " + e(", ".join(stale)))
        desk = perf.get("desk") or {}
        if desk.get("n"):
            absr = f", 평균 {pct(desk['ret'])} vs SPY {pct(desk.get('spy'))}" if desk.get("ret") is not None else ""
            lines.append(f"본사 추천 성적 {pct(desk.get('mean')).replace('%', '%p')} (SPY 대비, {desk['n']}건{absr})")

    fails = dept_failures()
    if fails:
        lines.append("🔴 <b>부서 실패</b>: " + e("; ".join(fails[:4])))

    ev = D.events()
    if isinstance(ev, list):
        soon = [x for x in ev if (x["kind"] == "reminder" and x["days"] <= 14) or (x["kind"] != "reminder" and x["days"] <= 2)]
        if soon:
            lines.append("\n📅 " + e(" · ".join(f"{'오늘' if x['days'] == 0 else 'D-' + str(x['days'])} {x['title']}" for x in soon[:4])))

    c = D.costs()
    if isinstance(c, dict) and "month_total" in c:
        lines.append(f"이번 달 AI 비용 ${c['month_total'] or 0:.2f}")
    link = dash_link()
    if link:
        lines.append(f'\n<a href="{link}">대시보드 열기</a>')
    return "\n".join(lines)


# ---------- 주간 회의 ----------
def weekly_text(which: str) -> str:
    import dashboard as D
    path = Path("reports/개선일지.md" if which == "improve" else "reports/진화일지.md")
    j = D.journal_top(path, limit=5)
    name = "주간 개선 회의" if which == "improve" else "주간 진화 회의"
    if not j:
        return f"🗳 <b>{name}</b>: 기록을 찾지 못했습니다."
    lines = [f"🗳 <b>{name} 결과</b> ({e(j['title'].split()[0])})"]
    lines += [f"· {e(x)}" for x in j["decisions"]] or ["· 결정 없음"]
    if j.get("ai"):
        lines.append(f"\n{e(j['ai'][:300])}")
    from home_repo import state_repository
    repo = state_repository()   # 제안 Issue 는 장부 저장소에 올라온다
    if repo:
        lines.append(f'\n<a href="https://github.com/{repo}/issues">새 제안(Issue) 확인</a>')
    return "\n".join(lines)


# ---------- 연결 시험 ----------
def test() -> None:
    cid = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not cid:
        upd = tg("getUpdates", {}).get("result", [])
        chats = [u.get("message", {}).get("chat", {}) for u in upd if u.get("message")]
        if not chats:
            print("봇에게 온 메시지가 없습니다. 텔레그램에서 내 봇을 열고 '시작(Start)'을 누르거나 아무 말이나 보낸 뒤 다시 실행하세요.")
            return
        cid = str(chats[-1]["id"])
        print(f"내 채팅 번호(chat id): {cid}")
        print("이 숫자를 GitHub 비밀값 TELEGRAM_CHAT_ID 로 등록하세요.")
    send("✅ <b>AI 증권사 알림 연결 성공</b>\n앞으로 아침 요약, 실패 경보, 주간 회의 결과가 여기로 옵니다.", cid)
    print("시험 메시지를 보냈습니다. 텔레그램을 확인하세요.")


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "daily":
            send(daily_text())
        elif cmd == "failure":
            name, url = (sys.argv[2:4] + ["", ""])[:2]
            send(f"🔴 <b>실패: {e(name)}</b>\n{datetime.now(KST):%m-%d %H:%M} · 본사(ai-securities)\n"
                 + (f'<a href="{html.escape(url)}">로그 보기</a>' if url else ""))
        elif cmd == "weekly":
            send(weekly_text(sys.argv[2] if len(sys.argv) > 2 else "improve"))
        elif cmd == "test":
            test()
            return
        else:
            print(__doc__)
            return
        print(f"알림 전송 완료 ({cmd})")
    except Exception as ex:  # 알림 실패: 기록하고 실패 코드로 끝냄 (워크플로에서 '실패한 단계'로 집계)
        print(f"알림 전송 실패: {type(ex).__name__}: {ex}")
        sys.exit(1)


if __name__ == "__main__":
    main()
