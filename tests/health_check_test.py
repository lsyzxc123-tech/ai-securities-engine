"""건강검진(scripts/health_check.py) 시험 — 가짜 자료·임시 git 저장소만 씀 (인터넷·AI 호출 없음).

  python tests/health_check_test.py
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import health_check as H  # noqa: E402

KST = timezone(timedelta(hours=9))
FAILS = []


def ok(cond, name):
    print(("통과 " if cond else "실패 ") + name)
    if not cond:
        FAILS.append(name)


def levels(items, area):
    return {i["level"] for i in items if i["area"] == area}


def make_root(tmp: Path, sig="2026-11-23") -> Path:
    (tmp / "ledger").mkdir(parents=True)
    (tmp / "desk/features").mkdir(parents=True)
    (tmp / "desk/agents").mkdir(parents=True)
    (tmp / "firm").mkdir()
    (tmp / "firm/dashboard.yaml").write_text("prices_per_mtok:\n  m: {input: 1.0, output: 1.0}\n", encoding="utf-8")
    pd.DataFrame({"date": ["2026-11-19", "2026-11-20", "2026-11-23"], "equity": [100000, 99500, 99800]}).to_csv(
        tmp / "ledger/shadow_equity.csv", index=False)
    pd.DataFrame([
        {"id": "a", "ticker": "A", "status": "closed", "entry_date": "2026-11-19", "entry": 10.0, "exit": 9.0,
         "exit_date": "2026-11-20", "shares": 100, "pnl_usd": -100.0, "risk_usd": 100.0, "r_multiple": -1.0},
        {"id": "b", "ticker": "B", "status": "open", "entry_date": "2026-11-20", "entry": 20.0, "exit": None,
         "exit_date": None, "shares": 50, "pnl_usd": None, "risk_usd": 50.0, "r_multiple": None},
        {"id": "c", "ticker": "C", "status": "closed", "entry_date": None, "entry": None, "exit": None,
         "exit_date": None, "shares": None, "pnl_usd": None, "risk_usd": None, "r_multiple": None},
    ]).to_csv(tmp / "ledger/shadow_book.csv", index=False)
    (tmp / "ledger/gate_state.json").write_text(json.dumps({"signal_date": sig, "equity": 99800, "px_missing": []}), encoding="utf-8")
    for d in ["2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20", sig]:
        pd.DataFrame({"ticker": [f"T{i}" for i in range(40)]}).to_csv(tmp / f"desk/features/{d}.csv", index=False)
    (tmp / f"desk/features/{sig}-news.json").write_text("{}", encoding="utf-8")
    pd.DataFrame({"ticker": ["A"]}).to_csv(tmp / f"desk/agents/{sig}.csv", index=False)
    return tmp


NOW = datetime(2026, 11, 24, 9, 30, tzinfo=KST)

with tempfile.TemporaryDirectory() as t:
    root = make_root(Path(t))
    items = H.run_checks(root, "success", [], NOW, None)
    ok(H.overall(items) == "정상", "정상 자료 → 정상")

    # 실행 실패
    ok(H.overall(H.check_run("failure", ["특징표 만들기"])) == "장애", "일일 업무 실패 → 장애")
    ok("특징표 만들기" in H.check_run("failure", ["특징표 만들기"])[0]["msg"], "실패 단계 이름 표시")
    ok(H.overall(H.check_run("cancelled", [])) == "경고", "취소 → 경고")

    # 데이터: 특징표 줄 수 부족 / 없음 / 뉴스 없음 / 시세 누락 / 지연
    pd.DataFrame({"ticker": ["X"] * 10}).to_csv(root / "desk/features/2026-11-23.csv", index=False)
    ok(levels(H.check_data(root, NOW), "데이터") == {"경고"}, "특징표 줄 수 부족 → 경고")
    (root / "desk/features/2026-11-23.csv").write_text("ticker\n", encoding="utf-8")
    ok("장애" in levels(H.check_data(root, NOW), "데이터"), "특징표 0줄 → 장애")
    (root / "desk/features/2026-11-23.csv").unlink()
    ok("장애" in levels(H.check_data(root, NOW), "데이터"), "특징표 없음 → 장애")
with tempfile.TemporaryDirectory() as t:
    root = make_root(Path(t))
    (root / "desk/features/2026-11-23-news.json").unlink()
    (root / "ledger/gate_state.json").write_text(json.dumps({"signal_date": "2026-11-23", "equity": 99800,
                                                             "px_missing": [{"ticker": "ZZ"}]}), encoding="utf-8")
    msgs = " ".join(i["msg"] for i in H.check_data(root, NOW))
    ok("뉴스" in msgs and "ZZ" in msgs, "뉴스 없음·시세 누락 → 경고 문구")
    late = datetime(2026, 12, 1, 9, 0, tzinfo=KST)
    ok(any("거래일 늦음" in i["msg"] for i in H.check_data(root, late)), "신호일 지연 → 경고")

    # 비용 (같은 작업끼리 비교)
    def cdf(rows):
        return pd.DataFrame(rows, columns=["group", "day", "usd"])
    base = [("analyst", d, 0.01) for d in ["2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20"]]
    ok(H.overall(H.check_cost(cdf(base + [("analyst", "2026-11-23", 0.05)]), "2026-11-23")) == "경고", "비용 7일 평균 2배 초과 → 경고")
    ok(H.overall(H.check_cost(cdf(base + [("analyst", "2026-11-23", 0.019)]), "2026-11-23")) == "정상", "비용 2배 미만 → 정상")
    ok(H.overall(H.check_cost(cdf(base + [("improve", "2026-11-21", 0.02), ("analyst", "2026-11-21", 0.012)]), "2026-11-21")) == "정상",
       "주간 회의(가끔 도는 작업)는 매일 작업과 따로 비교 → 오경보 없음")
    ok("보류" in H.check_cost(cdf([("analyst", "2026-11-22", 0.01), ("analyst", "2026-11-23", 0.5)]), "2026-11-23")[0]["msg"], "비교일 부족 → 보류")
    ok("최근 API 사용 없음" in H.check_cost(cdf(base + [("analyst", "2026-11-21", 0.5)]), "2026-11-24")[0]["msg"], "오래된 사용일은 다시 경보 안 함")
    u = pd.DataFrame({"timestamp_utc": ["2026-11-23 00:01", "2026-11-23 00:02"], "job": ["analyst:a", "analyst:b"], "model": ["m", "m"],
                      "input_tokens": [1_000_000, 0], "output_tokens": [0, 500_000]})
    dc = H.daily_costs(u, {"m": {"input": 1.0, "output": 1.0}})
    ok(len(dc) == 1 and abs(dc["usd"].iloc[0] - 1.5) < 1e-9, "일별·작업별 비용 계산 (analyst:* 묶음)")

    # 장부 무결성
    bk = pd.read_csv(root / "ledger/shadow_book.csv")
    orig = bk.copy()
    bk.loc[0, "pnl_usd"] = -50.0
    bk.loc[0, "r_multiple"] = -0.5
    bk.to_csv(root / "ledger/shadow_book.csv", index=False)
    ok("장애" in levels(H.check_ledger(root), "장부"), "손익 계산 불일치 → 장애")
    pd.concat([orig, orig.iloc[[0]]]).to_csv(root / "ledger/shadow_book.csv", index=False)
    ok("장애" in levels(H.check_ledger(root), "장부"), "거래 번호 중복 → 장애")
    b2 = orig.copy()
    b2.loc[1, "exit_date"] = "2026-11-23"
    b2.to_csv(root / "ledger/shadow_book.csv", index=False)
    ok("장애" in levels(H.check_ledger(root), "장부"), "보유 중인데 청산일 → 장애")
    orig.to_csv(root / "ledger/shadow_book.csv", index=False)
    ok(levels(H.check_ledger(root), "장부") == {"정상"}, "원래 장부 → 정상")
    prev = orig.copy()
    prev.loc[0, "pnl_usd"] = -120.0
    ok("경고" in levels(H.check_ledger(root, prev), "장부"), "닫힌 거래 손익이 바뀜 → 경고")
    (root / "ledger/shadow_equity.csv").write_text("date,equity\n", encoding="utf-8")
    ok("장애" in levels(H.check_ledger(root), "장부"), "빈 자산 파일 → 장애")
    pd.DataFrame({"date": ["2026-11-20", "2026-11-20"], "equity": [1, 2]}).to_csv(root / "ledger/shadow_equity.csv", index=False)
    ok("장애" in levels(H.check_ledger(root), "장부"), "자산 날짜 중복 → 장애")
    pd.DataFrame({"date": ["2026-11-20", "2026-11-23"], "equity": [100000, 85000]}).to_csv(root / "ledger/shadow_equity.csv", index=False)
    (root / "ledger/gate_state.json").write_text(json.dumps({"signal_date": "2026-11-23", "equity": 85000}), encoding="utf-8")
    ok(levels(H.check_ledger(root), "장부") == {"경고"}, "하루 −15% → 경고")

# 되돌리기 계획
C = lambda sha, files, author="me", subject="x", body="", merge=False: {
    "sha": sha, "author": author, "subject": subject, "body": body, "files": files, "merge": merge}
todo, why = H.plan_revert([C("c3", ["ledger/shadow_book.csv"], "hq-bot"), C("c2", ["scripts/features.py"], merge=True),
                           C("c1", ["docs/x.md"])], set())
ok([c["sha"] for c in todo] == ["c2"] and not why, "자료·문서·봇 커밋 제외, 코드 커밋만")
todo, why = H.plan_revert([C("r1", ["scripts/a.py"], subject="Revert \"x\"", body="This reverts commit c2."),
                           C("c2", ["scripts/a.py"])], set())
ok(todo == [], "이미 되돌린 커밋·되돌리기 커밋 제외")
todo, why = H.plan_revert([C("c2", ["scripts/a.py"])], {"c2"})
ok(todo == [], "자동 개발 루프 감시 중인 머지는 건너뜀")
todo, why = H.plan_revert([C("c2", [".github/workflows/score.yml"])], set())
ok(bool(why), "워크플로 변경 → 자동 불가")
todo, why = H.plan_revert([C(f"c{i}", ["scripts/a.py"]) for i in range(6)], set())
ok(bool(why), "6개 초과 → 자동 불가")

# 실제 git 되돌리기 (임시 저장소)
with tempfile.TemporaryDirectory() as t:
    cwd = os.getcwd()
    os.chdir(t)
    try:
        g = lambda *a: subprocess.run(["git", *a], check=True, capture_output=True, text=True).stdout.strip()
        g("init", "-q", "-b", "main")
        g("config", "user.email", "t@t")
        g("config", "user.name", "t")
        Path("scripts").mkdir()
        Path("scripts/a.py").write_text("v = 1\n")
        g("add", ".")
        g("commit", "-qm", "base")
        base = g("rev-parse", "HEAD")
        Path("scripts/a.py").write_text("v = 2  # 고장\n")
        g("commit", "-qam", "bad")
        Path("ledger").mkdir()
        Path("ledger/x.csv").write_text("1\n")
        g("add", ".")
        g("-c", "user.name=hq-bot", "commit", "-qm", "일일 업무")
        cs = H.commits_since(base)
        todo, why = H.plan_revert(cs, set())
        ok(len(cs) == 2 and len(todo) == 1 and todo[0]["subject"] == "bad", "커밋 목록·후보 찾기")
        done, err = H.do_revert(todo)
        ok(done and Path("scripts/a.py").read_text() == "v = 1\n" and Path("ledger/x.csv").exists(),
           "코드만 되돌리고 장부는 그대로")
    finally:
        os.chdir(cwd)

# 현금 음수 (PR #60 에서 옮김, 2026-11-25) — 11-11 상황 재현: 시작 100,000, 청산 손실 −1,875, 보유 매수 108,092 → 현금 −9,967
with tempfile.TemporaryDirectory() as t:
    root = make_root(Path(t))
    (root / "firm/gate_rules.yaml").write_text("account_usd: 100000\n", encoding="utf-8")
    ok(levels(H.check_ledger(root), "장부") == {"정상"}, "현금 양수(98,900) → 정상")
    bk = pd.read_csv(root / "ledger/shadow_book.csv")
    bk.loc[bk["id"] == "a", ["exit", "pnl_usd", "risk_usd", "r_multiple"]] = [-8.75, -1875.0, 1875.0, -1.0]
    bk.loc[bk["id"] == "a", "entry"] = 10.0
    bk.loc[bk["id"] == "b", ["entry", "shares"]] = [108.092, 1000]
    bk.to_csv(root / "ledger/shadow_book.csv", index=False)
    items = [i for i in H.check_ledger(root) if "현금" in i["msg"]]
    ok(len(items) == 1 and items[0]["level"] == "경고" and "-9,967" in items[0]["msg"],
       f"11-11 재현: 현금 −9,967 → 경고 1건 ({[i['msg'] for i in items]})")
    ok("장애" not in levels(H.check_ledger(root), "장부"), "현금 음수는 장애가 아님 (자동 되돌리기 안 함)")
    pend = pd.concat([bk, pd.DataFrame([{"id": "p", "ticker": "P", "status": "pending", "entry_date": None, "entry": 500.0,
                                          "shares": 1000}])], ignore_index=True)
    bk.loc[bk["id"] == "b", "shares"] = 900
    pend.loc[pend["id"] == "b", "shares"] = 900
    pend.to_csv(root / "ledger/shadow_book.csv", index=False)
    ok(not [i for i in H.check_ledger(root) if "현금" in i["msg"]], "진입 대기(pending) 줄은 현금에서 빼지 않음")

# 기록에서 마지막 정상 커밋
with tempfile.TemporaryDirectory() as t:
    p = Path(t) / "log.csv"
    p.write_text("checked_utc,status,main_sha,run_id,run_conclusion,n_warn,n_fail,reverted\n"
                 "x,정상,aaa,1,success,0,0,\nx,경고,bbb,2,success,1,0,\nx,장애,ccc,3,failure,0,1,\n", encoding="utf-8")
    ok(H.last_healthy_sha(p) == "bbb", "마지막 정상·경고 커밋 = 기준")

# 경보 문구
res = {"status": "장애", "checked_kst": "2026-11-24 09:40", "run_url": "u",
       "items": [{"area": "장부", "level": "장애", "msg": "a<b"}], "revert": {"done": True, "commits": ["abc1234"], "base": "f" * 40}}
m = H.message(res)
ok("🚨" in m and "a&lt;b" in m and "abc1234" in m, "경보 문구 (HTML 이스케이프·되돌린 커밋)")

print(f"\n{'모두 통과' if not FAILS else f'실패 {len(FAILS)}개: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
