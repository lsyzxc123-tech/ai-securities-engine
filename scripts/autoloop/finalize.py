"""점검관 실행 뒤처리 — 점검관이 만든 변경을 규칙대로 나눠 올리고 텔레그램으로 보고한다.

  - reports/점검/ 아래 문서·분석      → main 에 바로 저장
  - desk/·ledger/ 등 장부 변경        → 버림 (점검관은 장부를 바꾸지 않는다)
  - 실전 자금 매매 관련 변경          → PR 을 만들지 않음, 보고만
  - 그 밖의 코드 변경                 → PR 생성 → 검사 → 통과 시 "승인 N" 안내
                                        (보호 파일이 섞이면 자동 머지 불가 표시, GitHub 직접 검토 안내)
사용법: python3 scripts/autoloop/finalize.py <점검관 결과 json> [프로그램 점검 결과 json]
"""
import html
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoloop import common as C  # noqa: E402

DISCARD = [r"^desk/", r"^ledger/", r"__pycache__/", r"^depts/", r"^ops/"]   # 장부·루프 상태(경보 기준값 포함)는 AI 가 못 바꿈


def changed() -> list[tuple[str, str]]:
    """(상태, 경로) — 상태 D 는 삭제."""
    raw = subprocess.run(["git", "status", "--porcelain", "-z", "--untracked-files=all"],
                         capture_output=True, text=True, check=True).stdout
    out, parts, i = [], raw.split("\0"), 0
    while i < len(parts):
        ent = parts[i]
        i += 1
        if len(ent) < 4:
            continue
        st, path = ent[:2], ent[3:]
        if "R" in st or "C" in st:   # 이름 바꿈: 다음 칸이 옛 이름
            i += 1
        out.append(("D" if "D" in st else "M", path))
    return out


def e(x) -> str:
    return html.escape(str(x), quote=False)


def main() -> int:
    res_path = Path(sys.argv[1])
    res = json.loads(res_path.read_text(encoding="utf-8")) if res_path.exists() else {}
    summary = res.get("summary") or "(점검관 요약 없음)"
    today = C.now_utc().astimezone(C.KST).strftime("%Y-%m-%d")

    files = changed()
    junk = [p for _, p in files if C.match(p, DISCARD)]
    if junk:   # 장부·루프 상태는 점검관이 바꾸지 않는다 → 되돌림
        C.sh("git", "checkout", "--", "desk", "ledger", "ops", check=False)
        C.sh("git", "clean", "-fdq", "--", "desk", "ledger", "ops", check=False)
        print("점검관이 바꾼 장부·상태 파일 되돌림: " + ", ".join(junk[:10]))
    st = C.load_state()   # 되돌린 뒤에 읽는다 (AI 가 상태 파일을 고쳤어도 반영되지 않게)
    files = [(s, p) for s, p in changed() if not C.match(p, DISCARD)]
    reports = [p for _, p in files if C.match(p, C.DIRECT_OK)]
    code = [(s, p) for s, p in files if not C.match(p, C.DIRECT_OK)]

    # 코드 변경은 임시 보관 후 작업 폴더를 main 상태로 되돌림
    stash = Path(tempfile.mkdtemp(prefix="inspector-code-"))
    for s, p in code:
        if s != "D":
            (stash / p).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, stash / p)
    if code:
        C.sh("git", "checkout", "--", *[p for s, p in code if subprocess.run(
            ["git", "cat-file", "-e", f"HEAD:{p}"], capture_output=True).returncode == 0], check=False)
        for s, p in code:
            if subprocess.run(["git", "cat-file", "-e", f"HEAD:{p}"], capture_output=True).returncode != 0:
                Path(p).unlink(missing_ok=True)

    # 1) 문서·분석 → main
    if reports:
        C.commit_push(reports, f"docs(점검): 매일 점검 {today}")

    rc_path = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    rc = json.loads(rc_path.read_text(encoding="utf-8")) if rc_path and rc_path.exists() else {}
    from autoloop.daily_report import anomaly_lines
    weekly = C.now_utc().astimezone(C.KST).isoweekday() == 6
    head = "주간 정밀 점검" if weekly else "매일 점검 (이상 발견 → AI 분석)"
    msg = [f"🩺 <b>{head} {today}</b>", e(summary)]
    if rc.get("anomalies"):
        msg += [f"프로그램 점검 이상 {len(rc['anomalies'])}건:"] + anomaly_lines(rc)
    if not code:
        msg.append("· 코드 변경 제안 없음")
        C.log(st, "점검: 코드 변경 없음")
        finish(st, msg)
        return 0

    # 2) 실전 자금 관련 → 거부
    fake = [{"filename": p, "patch": (stash / p).read_text(encoding="utf-8", errors="replace") if (stash / p).exists() else ""}
            for _, p in code]
    prot, live = C.screen_changes(fake)
    if live:
        msg.append("⛔ 실전 자금 매매 관련 변경이 들어 있어 PR 을 만들지 않음: " + e(", ".join(live[:5])))
        C.log(st, f"점검: 실전 자금 관련 변경 거부 {live}")
        finish(st, msg)
        return 0

    # 3) PR 생성
    branch = f"inspector/{today}-{C.now_utc():%H%M}"
    C.sh("git", "checkout", "-q", "-b", branch)
    for s, p in code:
        if s == "D":
            C.sh("git", "rm", "-q", "--ignore-unmatch", "--", p)
        else:
            Path(p).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(stash / p, p)
    paths = [p for s, p in code if s != "D"]
    C.sh("git", "config", "user.name", "autoloop-bot")
    C.sh("git", "config", "user.email", "autoloop-bot@users.noreply.github.com")
    if paths:
        C.sh("git", "add", "--", *paths)
    title = (res.get("pr_title") or "점검관 수정 제안")[:80]
    C.sh("git", "commit", "-q", "-m", f"{title}\n\n자동 개발 루프(매일 점검관) {today}")
    C.sh("git", "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    sha = C.sh("git", "rev-parse", "HEAD")
    body = res.get("pr_body") or summary
    body += ("\n\n---\n자동 개발 루프(매일 점검관)가 만든 PR. 텔레그램 \"승인 N\" 으로만 머지된다."
             + ("\n\n**보호 파일 포함 — 자동 머지 불가. GitHub 에서 직접 검토.**\n" + "\n".join(f"- `{p}`" for p in prot) if prot else ""))
    pr = C.gh("POST", "/pulls", {"title": title, "head": branch, "base": "main", "body": body})
    n = pr["number"]
    try:
        C.gh("POST", f"/issues/{n}/labels", {"labels": ["autoloop"] + (["autoloop-manual"] if prot else [])})
    except Exception as ex:
        print(f"라벨 생략: {ex}")

    # 4) 검사 (PR 쪽 vs main 쪽)
    base_dir = Path(tempfile.mkdtemp(prefix="base-")) / "repo"
    head_dir = Path(tempfile.mkdtemp(prefix="head-")) / "repo"
    C.sh("git", "worktree", "add", "-q", "--detach", str(base_dir), "origin/main")
    C.sh("git", "worktree", "add", "-q", "--detach", str(head_dir), sha)
    out_json = Path(tempfile.mkdtemp()) / "checks.json"
    subprocess.run([sys.executable, str(base_dir / "scripts/autoloop/checks.py"), str(head_dir), str(base_dir), str(out_json)])
    chk = json.loads(out_json.read_text(encoding="utf-8")) if out_json.exists() else {"ok": False, "lines": ["검사 결과 없음"]}
    C.set_status(sha, chk["ok"], "통과" if chk["ok"] else "실패")
    C.gh("POST", f"/issues/{n}/comments", {"body": "### 자동 검사\n" + "\n".join(f"- {x}" for x in chk["lines"])
                                           + f"\n\n검사한 커밋: `{sha}`"})

    url = pr.get("html_url", "")
    head = f'🔧 <a href="{e(url)}">PR #{n}</a> {e(title)} · 바뀐 파일 {len(code)}개 · 커밋 <code>{sha[:7]}</code>'
    msg.append(head)
    msg += [f"· {e(x)}" for x in chk["lines"]]
    if not chk["ok"]:
        msg.append("❌ 검사 실패 — 승인 요청 안 함. PR 은 닫음")
        C.gh("PATCH", f"/pulls/{n}", {"state": "closed"})
        C.log(st, f"점검: PR #{n} 검사 실패로 닫음")
    elif prot:
        msg.append("🔒 보호 파일 포함 — 자동 머지 불가. GitHub 에서 직접 검토해 주세요: " + e(", ".join(prot[:5])))
        C.log(st, f"점검: PR #{n} 보호 파일 포함 (수동 검토)")
    else:
        st["reports"][str(n)] = {"sha": sha, "reported_utc": C.now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"), "title": title}
        msg.append(f"✅ 검사 통과 — 승인하려면 <b>승인 {n}</b>, 거절하려면 <b>거절 {n}</b>"
                   + (" (지금은 연습 모드: 승인해도 머지 안 함)" if st.get("mode") != "live" else ""))
        C.log(st, f"점검: PR #{n} 승인 요청 (커밋 {sha[:7]})")
        C.workflow_enable("approval-listener.yml", True)   # 승인 대기 PR 이 생겼으니 수신기 켬
    C.sh("git", "checkout", "-q", "main")
    finish(st, msg)
    return 0


def finish(st: dict, msg: list[str]) -> None:
    from autoloop.daily_report import mark_sent
    C.send("\n".join(msg))
    mark_sent(st)
    C.save_state(st)
    C.commit_push([str(C.STATE)], "chore(autoloop): 점검 기록")


if __name__ == "__main__":
    sys.exit(main())
