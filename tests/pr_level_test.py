"""PR 단계 판정(auto-merge-ok) 시험 — 인터넷·GitHub·실제 장부는 건드리지 않는다.

실제 ops/level4_paths.txt 로 '이런 PR 은 막히고, 이런 PR 은 통과'를 확인한다.
사용법: python3 tests/pr_level_test.py   (실패하면 종료 코드 1)
"""
import os
import subprocess
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import pr_level as P  # noqa: E402

RULES = P.parse_rules((REPO / "ops" / "level4_paths.txt").read_text(encoding="utf-8"))
AFTER = date(2026, 11, 26)          # 판정 전 금지 기간 뒤
DURING = date(2026, 11, 24)         # 판정 전 금지 기간 안
NEW_PR = datetime(2026, 11, 26, 1, 0, tzinfo=timezone.utc)
OLD_PR = datetime(2026, 11, 20, 1, 0, tzinfo=timezone.utc)
BODY = "목적: 대시보드 표 정리\n되돌리기 SHA: 274d91c\n"
MODEL = "claude-" + "sonnet-5-5"    # 문자열을 쪼개 둠 (이 시험 파일 자체가 줄 검사에 걸리지 않게 — 어차피 4단계 파일이지만)

fails = []


def ch(path, status="M", added=(), removed=(), old=None):
    return {"status": status, "path": path, "old_path": old or path, "added": list(added), "removed": list(removed)}


def run(name, changes, *, want_level, want_ok, today=AFTER, created=NEW_PR, body=BODY):
    r = P.classify(changes, RULES, today=today, created=created, body=body)
    ok = r["level"] == want_level and r["auto_merge_ok"] == want_ok
    why = (r["reasons"] + r["blocks"])[:1]
    print(f"{'통과' if ok else '실패'} | {name} | 단계 {r['level']} | {'자동 머지 가능' if r['auto_merge_ok'] else '막힘'}"
          + (f" | {why[0][:90]}" if why else ""))
    if not ok:
        fails.append(name)
    return r


print("결과 | 예시 PR | 판정 단계 | 자동 머지 | 첫 사유")
# ── 통과해야 하는 것 ──
run("문서만", [ch("docs/HANDOFF.md", added=["x"])], want_level=1, want_ok=True)
run("연구 코드만", [ch("scripts/research/engine.py", added=["x"] * 400)], want_level=2, want_ok=True)
run("새 사전 등록 파일 추가", [ch("research/prereg/R-012.md", "A", added=["x"])], want_level=2, want_ok=True)
run("R-020 이후 새 사전 등록은 그대로 2단계", [ch("research/prereg/R-020-1.md", "A", added=["x"])], want_level=2, want_ok=True)
run("새 연구 시험 파일 추가", [ch("tests/research_new_test.py", "A", added=["x"])], want_level=2, want_ok=True)
run("대시보드 버그 수정 (판정 뒤, 되돌리기 SHA 있음)", [ch("scripts/dashboard.py", added=["a"] * 40, removed=["b"] * 10)],
    want_level=3, want_ok=True)
run("워크플로 단계 이름만 수정", [ch(".github/workflows/dashboard.yml", added=["      - name: 새 이름"],
                                   removed=["      - name: 옛 이름"])], want_level=3, want_ok=True)
run("특징표 코드 수정", [ch("scripts/features.py", added=["x"] * 30)], want_level=3, want_ok=True)

# ── 4단계로 막혀야 하는 것 ──
run("게이트 코드 수정", [ch("scripts/gate.py", added=["x"])], want_level=4, want_ok=False)
run("게이트 이름 바꾸기 (옛 경로로 잡힘)", [ch("scripts/gate2.py", "R", old="scripts/gate.py")], want_level=4, want_ok=False)
run("거부권 규칙 수정", [ch("firm/gate_rules.yaml", added=["x"])], want_level=4, want_ok=False)
run("채점 코드 수정", [ch("scripts/score.py", added=["x"])], want_level=4, want_ok=False)
run("게이트 기준 문서 수정", [ch("docs/게이트_2주점검_기준.md", added=["x"])], want_level=4, want_ok=False)
run("게이트 기준 문서 새로 추가", [ch("docs/게이트_새기준.md", "A", added=["x"])], want_level=4, want_ok=False)
run("수익개선 기준 문서 수정", [ch("docs/수익개선_연구_기준.md", added=["x"])], want_level=4, want_ok=False)
run("Time Machine 판정 기준 문서 수정", [ch("docs/research/타임머신_방법.md", added=["x"])], want_level=4, want_ok=False)
run("기존 사전 등록 수정", [ch("research/prereg/R-011-1.md", added=["x"])], want_level=4, want_ok=False)
run("브로커 코드 수정", [ch("scripts/broker_alpaca.py", added=["x"])], want_level=4, want_ok=False)
run("새 주문 파일 추가", [ch("scripts/orders.py", "A", added=["x"])], want_level=4, want_ok=False)
run("포지션 수·비중 수정", [ch("firm/tunable.yaml", added=["top_n: 8"])], want_level=4, want_ok=False)
run("워크플로 cron 추가", [ch(".github/workflows/dashboard.yml", added=["  schedule:", "    - cron: '0 1 * * *'"])],
    want_level=4, want_ok=False)
run("워크플로 cron 삭제(끄기)", [ch(".github/workflows/score.yml", removed=["    - cron: '30 23 * * 1-5'"])],
    want_level=4, want_ok=False)
run("워크플로 쓰기 권한 추가", [ch(".github/workflows/dashboard.yml", added=["permissions:", "  contents: write"])],
    want_level=4, want_ok=False)
run("워크플로에 시크릿 추가", [ch(".github/workflows/notify.yml", added=["  KEY: ${{ secrets.NEW_KEY }}"])],
    want_level=4, want_ok=False)
run("코드에서 모델 바꾸기", [ch("scripts/analysts.py", added=[f'MODEL = "{MODEL}"'])], want_level=4, want_ok=False)
run("AI 호출 층 수정", [ch("scripts/llm.py", added=["x"])], want_level=4, want_ok=False)
run("자동 루프 mode 변경", [ch("ops/autoloop.json", added=['"mode": "live"'])], want_level=4, want_ok=False)
run("4단계 목록 자체 수정", [ch("ops/level4_paths.txt", removed=["file ^scripts/gate\\.py$"])], want_level=4, want_ok=False)
run("검사 워크플로 수정", [ch(".github/workflows/pr-tests.yml", added=["x"])], want_level=4, want_ok=False)
run("smoke 시험 수정", [ch("tests/smoke.py", removed=["assert x"])], want_level=4, want_ok=False)
# ── 2026-11-30 사용자 결정: smoke 는 시험 추가만 3단계, 새 워크플로·자동 실행 트리거는 4단계(비용) ──
run("smoke 시험 추가만 (기존 줄 그대로)", [ch("tests/smoke.py", added=["@case('새 시험')", "def _():", "    assert 1"])],
    want_level=3, want_ok=True)
run("smoke 빈 줄만 빠짐 + 시험 추가", [ch("tests/smoke.py", added=["assert 1"], removed=[""])], want_level=3, want_ok=True)
run("smoke 기존 시험 고침 (뺀 줄 있음)", [ch("tests/smoke.py", added=["assert True"], removed=["    assert r == 1"])],
    want_level=4, want_ok=False)
run("smoke 파일 삭제", [ch("tests/smoke.py", "D", removed=["x"])], want_level=4, want_ok=False)
run("smoke 파일 이름 변경", [ch("tests/smoke2.py", "R", old="tests/smoke.py")], want_level=4, want_ok=False)
run("새 워크플로 추가 (Actions 사용량)", [ch(".github/workflows/new-job.yml", "A", added=["name: x", "on: workflow_dispatch"])],
    want_level=4, want_ok=False)
run("워크플로에 push 트리거 추가", [ch(".github/workflows/dashboard.yml", added=["  push:"])], want_level=4, want_ok=False)
run("워크플로 on: 한 줄 형식 트리거 변경", [ch(".github/workflows/dashboard.yml", added=["on: [push, workflow_dispatch]"], removed=["on: workflow_dispatch"])],
    want_level=4, want_ok=False)
run("워크플로 step 의 git push 명령은 트리거 아님", [ch(".github/workflows/dashboard.yml", added=["        run: git push"])],
    want_level=3, want_ok=True)
run("워크플로에 pull_request 트리거 추가 (목록형)", [ch(".github/workflows/dashboard.yml", added=["  - pull_request:"])],
    want_level=4, want_ok=False)
run("Claude 규칙·권한 설정 수정", [ch(".claude/rules/compliance.md", removed=["| 4 사용자 전용 |"]),
                                ch(".claude/settings.json", added=["x"])], want_level=4, want_ok=False)
run("새 라이브러리", [ch("requirements.txt", added=["numba"])], want_level=4, want_ok=False)
run("장부 원본 직접 수정", [ch("ledger/shadow_equity.csv", added=["x"])], want_level=4, want_ok=False)
run("파일 3개 삭제 (대량 삭제)", [ch(f"scripts/old{i}.py", "D", removed=["x"]) for i in range(3)],
    want_level=4, want_ok=False)
run("파일 5개 이동 (구조 개편)", [ch(f"scripts/new/m{i}.py", "R", old=f"scripts/m{i}.py") for i in range(5)],
    want_level=4, want_ok=False)
run("코드 301줄 (안전 조건 ① 미달)", [ch("scripts/dashboard.py", added=["x"] * 301)], want_level=4, want_ok=False)

run("리스크 한도 제안 문서 새로 추가 (2026-11-25)", [ch("docs/risk-limits.md", "A", added=["sector_max: 30%"])],
    want_level=4, want_ok=False)
run("R-017~019 사전 등록 새로 추가 (2026-11-25)", [ch("research/prereg/R-018-1.md", "A", added=["x"])],
    want_level=4, want_ok=False)

# ── 2026-11-26 보강: 규칙·기준 파일 중 빠진 것 ──
run("CLAUDE.md 수정 (2026-11-26)", [ch("CLAUDE.md", added=["- 새 규칙"])], want_level=4, want_ok=False)
run("다른 루트 문서는 그대로 1단계", [ch("README.md", added=["x"])], want_level=1, want_ok=True)
run("실패 표시 장치 check_steps 수정", [ch("scripts/check_steps.py", removed=["sys.exit(1)"])], want_level=4, want_ok=False)
run("일일 업무에 continue-on-error 추가", [ch(".github/workflows/score.yml", added=["        continue-on-error: true"])],
    want_level=4, want_ok=False)
run("일일 업무에서 check_steps 단계 삭제", [ch(".github/workflows/score.yml", removed=["        run: python3 scripts/check_steps.py"])],
    want_level=4, want_ok=False)
run("연구 워크플로 continue-on-error 는 그대로 3단계", [ch(".github/workflows/research-tools.yml",
    added=["        continue-on-error: true"])], want_level=3, want_ok=True)
run("자동 머지 감시 워크플로 수정", [ch(".github/workflows/autoloop-revert.yml", added=["x"])], want_level=4, want_ok=False)
run("건강검진 기준 문서 수정", [ch("docs/건강검진_기준.md", added=["x"])], want_level=4, want_ok=False)
run("진화 엔진 판정 기준 수정", [ch("docs/research/진화엔진_기준.md", added=["x"])], want_level=4, want_ok=False)
run("승격 심사 기준 문서 추가", [ch("docs/promotion-rules.md", "A", added=["x"])], want_level=4, want_ok=False)
run("과거 재현 공식 구간 수정", [ch("ops/replay_registry.json", added=["x"])], want_level=4, want_ok=False)

# ── 재점검 동결 (2026-11-26, 2026-12-01 보완 8 로 12-19 까지 연장, 4차 재점검으로 다시 연장): 단계는 그대로, 자동 머지만 막음 ──
IN_CHECK = date(2026, 12, 1)
AFTER_CHECK = date(2027, 1, 7)
run("동결: 애널리스트 지침 수정 (점검 기간)", [ch("agents/news-v1.md", added=["x"])], today=IN_CHECK,
    want_level=3, want_ok=False)
run("동결: 3차 판정일 12-19 당일도 막힘", [ch("agents/news-v1.md", added=["x"])], today=date(2026, 12, 19),
    want_level=3, want_ok=False)
run("동결: 새 프롬프트 파일 추가도 막힘", [ch("prompts/debate_bull.md", "A", added=["x"])], today=IN_CHECK,
    want_level=3, want_ok=False)
run("동결: 분석 종목 목록 수정", [ch("firm/universe.txt", added=["TSLA"])], today=IN_CHECK, want_level=3, want_ok=False)
run("동결 풀림: 4차 판정일 다음 날부터 애널리스트 지침은 원래 단계대로", [ch("agents/news-v1.md", added=["x"])], today=AFTER_CHECK,
    want_level=3, want_ok=True)
run("동결 풀림: 4차 판정일 다음 날부터 분석 종목 목록", [ch("firm/universe.txt", added=["TSLA"])], today=AFTER_CHECK,
    want_level=3, want_ok=True)
run("동결 밖 파일은 그대로 (점검 기간)", [ch("scripts/dashboard.py", added=["x"])], today=IN_CHECK,
    want_level=3, want_ok=True)
run("규칙 파일: CLAUDE.md 도 PR 로만 (compliance.md 수정)", [ch(".claude/rules/compliance.md",
    removed=["  `CLAUDE.md` 도 PR 로만 올린다"])], want_level=4, want_ok=False)

# ── 3단계인데 자동 머지 금지 ──
run("3단계, 11/25 판정 전", [ch("scripts/dashboard.py", added=["x"])], today=DURING, want_level=3, want_ok=False)
run("3단계, 되돌리기 SHA 없음", [ch("scripts/dashboard.py", added=["x"])], body="설명만", want_level=3, want_ok=False)
run("11/24 이전에 열린 PR (연구 코드라도)", [ch("scripts/research/engine.py", added=["x"])], created=OLD_PR,
    want_level=2, want_ok=False)
run("판정 전이라도 연구 코드는 가능", [ch("scripts/research/engine.py", added=["x"])], today=DURING,
    want_level=2, want_ok=True)

# ── PR 댓글 (쉬운 한국어로 이유 표시) ──
def ccheck(name, ok, text=""):
    print(f"{'통과' if ok else '실패'} | {name}")
    if not ok:
        fails.append(name)
        print(text)


r4 = P.classify([ch("scripts/gate.py", added=["x"]), ch(".github/workflows/a.yml", added=["  contents: write"])],
                RULES, today=AFTER, created=NEW_PR, body=BODY)
t = P.comment_md(r4, 77)
ccheck("4단계 댓글: 분류 이름·파일·승인 방법", t.startswith(P.COMMENT_MARK) and "사용자 승인 필요 (4단계)" in t
       and "② 평가 기준" in t and "scripts/gate.py" in t and "③ 보안" in t and '"승인 #77"' in t, t)
r3 = P.classify([ch("scripts/dashboard.py", added=["x"])], RULES, today=DURING, created=NEW_PR, body=BODY)
t = P.comment_md(r3, 77)
ccheck("보류 댓글: 판정 전 기간 이유", "자동 머지 보류" in t and "관찰 기간" in t, t)
r1 = P.classify([ch("docs/a.md", added=["x"])], RULES, today=AFTER, created=NEW_PR, body=BODY)
ccheck("통과 댓글: 자동 머지 가능", "자동 머지 가능" in P.comment_md(r1))
print("\n[댓글 예시]\n" + P.comment_md(r4, 77))

# ── 규칙 파일·git 읽기 ──
try:
    P.parse_rules("file [고장")
    fails.append("고장 난 규칙 줄을 오류로 잡기")
    print("실패 | 고장 난 규칙 줄을 오류로 잡기")
except ValueError:
    print("통과 | 고장 난 규칙 줄을 오류로 잡기")

with tempfile.TemporaryDirectory() as d:
    g = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True)  # noqa: E731
    g("init", "-q", "-b", "main")
    g("config", "user.email", "t@t"), g("config", "user.name", "t")
    os.makedirs(f"{d}/scripts"), os.makedirs(f"{d}/docs")
    Path(f"{d}/scripts/gate.py").write_text("a = 1\n")
    Path(f"{d}/docs/메모.md").write_text("x\n", encoding="utf-8")
    g("add", "-A"), g("commit", "-qm", "base")
    g("checkout", "-qb", "pr")
    Path(f"{d}/scripts/gate.py").write_text("a = 2\n")
    Path(f"{d}/docs/메모.md").write_text("y\n", encoding="utf-8")
    g("commit", "-qam", "change")
    cwd = os.getcwd()
    os.chdir(d)
    try:
        cs = P.git_changes("main", "pr")
    finally:
        os.chdir(cwd)
    paths = sorted(c["path"] for c in cs)
    gate = [c for c in cs if c["path"] == "scripts/gate.py"]
    ok = paths == ["docs/메모.md", "scripts/gate.py"] and gate and gate[0]["added"] == ["a = 2"] \
        and P.classify(cs, RULES, today=AFTER, created=NEW_PR, body=BODY)["level"] == 4
    print(f"{'통과' if ok else '실패'} | 실제 git 차이 읽기 (한글 파일명 포함)")
    if not ok:
        fails.append("git 차이 읽기")

print("\n" + ("모두 통과" if not fails else f"실패 {len(fails)}건: {fails}"))
sys.exit(1 if fails else 0)
