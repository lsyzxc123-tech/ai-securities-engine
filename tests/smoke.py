"""가짜 데이터 시험 — 실제 장부·API를 건드리지 않고 핵심 동작을 확인한다.

사용법: python3 tests/smoke.py [시험할 저장소 폴더 (기본: 이 파일의 상위 폴더)]
임시 폴더 안에서 돌므로 ledger/·desk/ 는 바뀌지 않는다. 실패하면 종료 코드 1.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

REPO = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]).resolve()
WORK = Path(tempfile.mkdtemp(prefix="smoke-"))
for sub in ("firm", "agents"):
    if (REPO / sub).exists():
        shutil.copytree(REPO / sub, WORK / sub)
(WORK / "ledger").mkdir()
(WORK / "desk/candidates").mkdir(parents=True)
os.chdir(WORK)
sys.path.insert(0, str(REPO / "scripts"))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True

results = []


def case(name):
    def deco(fn):
        try:
            fn()
            results.append((name, True, ""))
        except Exception as e:
            results.append((name, False, f"{type(e).__name__}: {e}"))
        return fn
    return deco


@case("일일 업무 가드: 오늘 성공 실행이 있어도 자산 줄이 기대 거래일보다 이르면 예약 실행을 건너뛰지 않음 — 11-26·11-28 실행 재현 (daily_guard.should_skip)")
def _():
    import daily_guard as DG
    ET = ZoneInfo("America/New_York")
    ok_run = [{"id": 1, "created_at": "2026-11-28T01:14:00Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch"}]
    # 11-28 재현: 10:14 KST 수동 성공(하루 전 시세) + 자산 줄 11-25, 기대 거래일 11-27 → 14:00 예약은 다시 돈다
    skip, why = DG.should_skip(ok_run, "2026-11-28", 2, "schedule", eq_last="2026-11-25", expected="2026-11-27")
    assert not skip and "다시 실행" in why, why
    # 예전 규칙이었다면 건너뛰었음 (자산 줄 정보 없이 부르면 예전과 같음)
    assert DG.should_skip(ok_run, "2026-11-28", 2, "schedule")[0]
    # 11-26 재현: 수동 성공 + 자산 줄 11-24, 기대 11-25 → 다시 돈다
    run26 = [{**ok_run[0], "created_at": "2026-11-26T01:00:00Z"}]
    assert not DG.should_skip(run26, "2026-11-26", 2, "schedule", eq_last="2026-11-24", expected="2026-11-25")[0]
    # 정상일: 자산 줄이 기대 거래일까지 있으면 늦은 예약은 건너뜀 (중복 0) · 휴장일 다음 날(기대 11-25)도 건너뜀
    assert DG.should_skip(ok_run, "2026-11-28", 2, "schedule", eq_last="2026-11-27", expected="2026-11-27")[0]
    assert DG.should_skip(run26, "2026-11-27", 2, "schedule", eq_last="2026-11-25", expected="2026-11-25")[0] is False   # 다른 날(11-26) 실행은 안 셈
    run27 = [{**ok_run[0], "created_at": "2026-11-27T01:00:00Z"}]
    assert DG.should_skip(run27, "2026-11-27", 2, "schedule", eq_last="2026-11-25", expected="2026-11-25")[0]
    # 수동 실행은 항상 실행, 성공 실행이 없으면 실행 (예전과 같음)
    assert not DG.should_skip(ok_run, "2026-11-28", 2, "workflow_dispatch", eq_last="2026-11-27", expected="2026-11-27")[0]
    assert not DG.should_skip([{**ok_run[0], "conclusion": "failure"}], "2026-11-28", 2, "schedule", eq_last="2026-11-27", expected="2026-11-27")[0]
    # equity_status: 자산 파일 마지막 날짜 + 달력 기대 거래일 (11-28 08:47 KST = 미국 11-27 18:47, 반일장 뒤)
    p = Path("ledger/shadow_equity_guard_test.csv")
    p.write_text("date,equity\n2026-11-24,100.0\n2026-11-25,101.0\n", encoding="utf-8")
    assert DG.equity_status(p, datetime(2026, 11, 27, 18, 47, tzinfo=ET)) == ("2026-11-25", "2026-11-27")
    assert DG.equity_status(p, datetime(2026, 11, 26, 18, 47, tzinfo=ET)) == ("2026-11-25", "2026-11-25")   # 휴장일
    assert DG.equity_status(Path("ledger/없는파일.csv"), datetime(2026, 11, 27, 18, 47, tzinfo=ET))[0] is None
    p.unlink()
    # 예약 시각 08:47 KST 는 미국 동부 18:47 (마감 뒤) — 이 실행이 그 전날 봉을 기대하는 것이 맞는지
    assert DG.SCHEDULE_KST == "08:47"


@case("단계 실패 확인 (check_steps)")
def _():
    f = REPO / "scripts/check_steps.py"
    env = {**os.environ, "STEPS_JSON": json.dumps({"gate": {"outcome": "failure"}, "a": {"outcome": "success"}})}
    assert subprocess.run([sys.executable, str(f)], env=env, capture_output=True).returncode == 1
    env["STEPS_JSON"] = json.dumps({"a": {"outcome": "success"}})
    assert subprocess.run([sys.executable, str(f)], env=env, capture_output=True).returncode == 0
    env["STEPS_JSON"] = json.dumps({"c1": {"outcome": "failure"}, "a": {"outcome": "success"}})
    env["IGNORE_FAILED"] = "c1,"
    assert subprocess.run([sys.executable, str(f)], env=env, capture_output=True).returncode == 0


@case("주간 회의 빠짐 감시: 일지 마지막 기록이 8일 이상 전이면 알림 — 11-29 진화 회의 누락 재현 (weekly_watch.missing)")
def _():
    import weekly_watch as WW
    from datetime import date as D
    root = Path("weekly_watch_case")
    (root / "reports").mkdir(parents=True, exist_ok=True)
    evo = "# 진화일지\n\n## 2026-11-22 주간 진화 회의\n내용\n## 2026-11-15 주간 진화 회의\n"
    imp = "# 개선일지\n\n## 2026-11-28 주간 개선 회의\n"
    (root / "reports/진화일지.md").write_text(evo, encoding="utf-8")
    (root / "reports/개선일지.md").write_text(imp, encoding="utf-8")
    # 11-29(일) 진화 회의가 안 옴 → 화 12-01 감시: 9일째 → 진화 회의만 알림
    got = WW.missing(root, D(2026, 12, 1))
    assert len(got) == 1 and got[0].startswith("주간 진화 회의: 마지막 기록 2026-11-22 (9일 전)"), got
    # 정상: 일요일에 열렸으면 화요일 감시는 조용
    (root / "reports/진화일지.md").write_text("## 2026-11-29 주간 진화 회의\n" + evo, encoding="utf-8")
    assert WW.missing(root, D(2026, 12, 1)) == []
    # 토요일 아침 감시(개선 회의 예약 전): 지난 토요일 기록은 7일 전 → 아직 알림 안 함 / 다음 화요일(10일째)엔 알림
    assert WW.missing(root, D(2026, 12, 5)) == []
    (root / "reports/진화일지.md").write_text("## 2026-12-06 주간 진화 회의\n## 2026-11-29 주간 진화 회의\n" + evo, encoding="utf-8")
    assert [m.split(":")[0] for m in WW.missing(root, D(2026, 12, 8))] == ["주간 개선 회의"]
    # 미래 날짜 기록은 무시, 일지가 없으면 알림
    assert WW.last_meeting("## 2026-12-20 주간 진화 회의\n## 2026-11-29 주간 진화 회의\n", "주간 진화 회의", D(2026, 12, 1)) == D(2026, 11, 29)
    (root / "reports/개선일지.md").unlink()
    assert any("읽지 못함" in m for m in WW.missing(root, D(2026, 12, 1)))
    shutil.rmtree(root)
    # 실제 저장소 일지도 제목 줄을 읽는다
    real = (REPO / "reports/진화일지.md").read_text(encoding="utf-8")
    assert WW.last_meeting(real, "주간 진화 회의", D(2026, 11, 29)) is not None


@case("워크플로 켜기/끄기: 이미 그 상태면 요청 안 함 (autoloop.common.workflow_enable)")
def _():
    from autoloop import common as C
    calls, orig = [], C.gh
    C.gh = lambda m, path, body=None, token=None: (calls.append((m, path)), {"state": "disabled_manually"})[1]
    try:
        C.workflow_enable("approval-listener.yml", False)
        assert [c[0] for c in calls] == ["GET"], calls          # 이미 꺼짐 → 끄기 요청 없음
        calls.clear()
        C.workflow_enable("approval-listener.yml", True)
        assert [c[0] for c in calls] == ["GET", "PUT"] and calls[1][1].endswith("/enable"), calls
    finally:
        C.gh = orig


@case("연구 비용: ① 사전 등록 비용이 실험 1회 합계에 이어짐 (autoloop.research.cmd_prereg)")
def _():
    from autoloop import common as C
    from autoloop import research as RS
    d = Path(tempfile.mkdtemp())
    keep = (C.STATE, C.commit_push, C.send, RS.read_prereg, RS.prereg_path, RS.backlog.set_status)
    try:
        C.STATE = d / "autoloop.json"
        C.commit_push = lambda *a, **k: True
        C.send = lambda *a, **k: None
        RS.backlog.set_status = lambda *a, **k: None
        (d / "p.md").write_text("x", encoding="utf-8")
        RS.prereg_path = lambda exp: d / "p.md"
        RS.read_prereg = lambda exp: {"task": "R-9", "hypothesis": "h", "variants": ["a"],
                                      "research_window": {"start": "2016-01-01", "end": "2022-12-31"},
                                      "holdout_window": {"start": "2023-01-01"}}
        for prev, want in [({"exp": "R-9-1", "cost_usd": 0.22}, 0.22), ({"cost_usd": 0.26}, 0.0)]:
            st = C.load_state()
            st["research"]["current"] = prev
            C.save_state(st)
            assert RS.cmd_prereg("R-9-1") == 0
            got = C.load_state()["research"]["current"]["cost_usd"]
            assert got == want, (prev, got)
    finally:
        C.STATE, C.commit_push, C.send, RS.read_prereg, RS.prereg_path, RS.backlog.set_status = keep


@case("Claude 단계 턴 초과만이면 성공으로 판정 (autoloop.claude_check)")
def _():
    from autoloop import claude_check as CC
    d = Path(tempfile.mkdtemp())
    ex, allowed = d / "exec.json", d / "prereg.md"
    res = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 17, "total_cost_usd": 0.26}
    ex.write_text(json.dumps([{"type": "system"}, res]), encoding="utf-8")
    assert CC.judge("failure", str(ex), 15, str(allowed)) == (False, False, "")        # 파일이 없으면 실패
    allowed.write_text("x", encoding="utf-8")
    assert CC.judge("failure", str(ex), 15, str(allowed)) == (True, True, "턴 초과(17/15)")
    assert CC.judge("success", str(ex), 30, str(allowed)) == (True, False, "")
    ex.write_text(json.dumps([{**res, "subtype": "error_max_turns", "is_error": True}]), encoding="utf-8")
    assert CC.judge("failure", str(ex), 15, str(allowed))[0] is False                   # 진짜 오류는 실패
    assert CC.judge("failure", "", 15, str(allowed))[0] is False                        # 결과 파일 없음
    assert CC.judge("skipped", str(ex), 15, str(allowed))[0] is False


@case("AI 답변 잘림 → 실패 처리 (llm)")
def _():
    class U: input_tokens, output_tokens = 1, 9
    class B:
        type, text = "text", '{"picks":[{"ticker":"AA'
    class M: content, stop_reason, usage = [B()], "max_tokens", U()
    class C:
        def __init__(self, **k): self.messages = self
        def create(self, **k): return M()
    sys.modules["anthropic"] = types.SimpleNamespace(Anthropic=C)
    os.environ["ANTHROPIC_API_KEY"] = "dummy"
    import llm
    try:
        llm.call("m", "s", "u", 9, "smoke", 99)
    except llm.TruncatedResponse:
        return
    raise AssertionError("잘린 답변이 실패로 처리되지 않음")


@case("티켓: 부서별 최신 신호일·섀도·미래 제외 (gate.make_tickets)")
def _():
    import gate as G
    G.CAND = Path("desk/candidates")
    today = pd.Timestamp(datetime.now(ZoneInfo("America/New_York")).date())
    prev = today - pd.offsets.BDay(1)
    old = today - pd.offsets.BDay(5)
    fut = today + pd.Timedelta(days=3)
    rows = {
        "earnings-ai": [(today, "BBB", 3), (today, "AAA", 2), (today, "CCC", 1)],
        "chart-rules": [(prev, "AAA", 9), (prev, "DDD", 5), (prev, "EEE", 1)],
        "swing-lab": [(prev, "FFF", 9)],
        "analyst-desk": [(old, "GGG", 90)],
        "chart-ai": [(fut, "HHH", 9)],
    }
    for dept, rs in rows.items():
        pd.DataFrame([{"date": d.strftime("%Y-%m-%d"), "dept": dept, "ticker": t, "score": s} for d, t, s in rs]) \
            .to_csv(G.CAND / f"{dept}.csv", index=False)
    params = {"weight_earnings-ai": 0.5, "weight_chart-rules": 0.5, "weight_swing-lab": 0.0,
              "weight_analyst-desk": 0.5, "weight_chart-ai": 0.5, "min_composite": 0.3, "top_n": 5}
    sig, t = G.make_tickets(params, {"tickets": {"max_lag_bdays": 1}})
    assert sig == today.strftime("%Y-%m-%d"), sig
    assert list(t["ticker"])[0] == "AAA", list(t["ticker"])
    assert "FFF" not in set(t["ticker"]) and "GGG" not in set(t["ticker"]) and "HHH" not in set(t["ticker"])


def _fr_px(last: str, tickers=("SPY", "AAA", "BBB")) -> dict:
    idx = pd.bdate_range("2026-08-03", last)
    idx = idx[idx != pd.Timestamp("2026-11-26")]   # 휴장일
    out = {}
    for i, t in enumerate(tickers):
        base = 100.0 + 10 * i
        c = pd.Series([base + (k % 7) * 0.5 for k in range(len(idx))], index=idx)
        out[t] = pd.DataFrame({"Open": c - 0.2, "High": c + 1.0, "Low": c - 1.0, "Close": c, "Volume": 5e6}, index=idx)
    return out


@case("시세 신선도: 받아야 할 거래일 봉이 없으면 '시세 없음', 다음 거래일 봉이 이미 있으면 '판정 늦음' — 11-26·11-28 실행 재현 (freshness.check)")
def _():
    import freshness as FR
    ET = ZoneInfo("America/New_York")
    # 11-26 KST 실행 재현: 미국 11-25 20:00, 야후가 11-25 줄을 값 없이 줌 → 마지막 값 있는 봉 11-24
    r = FR.check(_fr_px("2026-11-24"), "2026-11-25", True, datetime(2026, 11, 25, 20, 0, tzinfo=ET))
    assert r["status"] == "시세 없음" and r["expected_session"] == "2026-11-25" and r["missing_sessions"] == 1, r
    # 11-28 KST 실행 재현: 미국 11-27 20:14 (반일장 뒤), 11-27 줄 값 없음 → 마지막 봉 11-25 (휴장일 11-26 은 빠진 날로 안 셈)
    r = FR.check(_fr_px("2026-11-25"), "2026-11-27", True, datetime(2026, 11, 27, 20, 14, tzinfo=ET))
    assert r["status"] == "시세 없음" and r["missing_sessions"] == 1 and r["stale_tickers"] == ["AAA", "BBB", "SPY"], r
    # 값이 다 온 날 → ok (휴장일 저녁도 ok: 기대 거래일 = 11-25)
    assert FR.check(_fr_px("2026-11-27"), "2026-11-27", True, datetime(2026, 11, 27, 20, 14, tzinfo=ET))["status"] == "ok"
    assert FR.check(_fr_px("2026-11-25"), "2026-11-25", True, datetime(2026, 11, 26, 18, 47, tzinfo=ET))["status"] == "ok"
    # 장중 실행(오늘 봉은 drop_unsettled 가 뺌) → 기대 거래일 = 전 거래일 → ok
    assert FR.check(_fr_px("2026-11-27"), "2026-11-27", True, datetime(2026, 11, 30, 10, 0, tzinfo=ET))["status"] == "ok"
    # 신호일 11-27 을 12-01 실행(미국 11-30 저녁)에서 처음 판정하려 함 → 11-30 시가를 이미 봤으므로 건너뜀
    r = FR.check(_fr_px("2026-11-30"), "2026-11-27", True, datetime(2026, 11, 30, 18, 47, tzinfo=ET))
    assert r["status"] == "판정 늦음", r
    assert FR.check(_fr_px("2026-11-30"), "2026-11-27", False, datetime(2026, 11, 30, 18, 47, tzinfo=ET))["status"] == "ok"   # 새 티켓 없으면 장부만 갱신


@case("시세 신선도: '시세 없음' 날은 장부 파일을 바이트 그대로 두고 기록 1줄만 · 값이 다 온 날은 검사 전과 결과가 바이트 같음 (gate.main)")
def _():
    import freshness as FR
    import gate as G
    ET = ZoneInfo("America/New_York")
    orig = {k: getattr(G, k) for k in ("download", "make_tickets", "meta")}
    orig_check = FR.check
    tickets = pd.DataFrame({"ticker": ["AAA", "BBB"], "composite": [0.9, 0.8], "depts": ["analyst-desk", "analyst-desk"]})
    files = [G.LOG, G.BOOK, G.EQUITY, G.STATE, FR.STATUS]
    seed = {G.BOOK: ",".join(G.BOOK_COLS) + "\n", G.EQUITY: "date,equity\n2026-11-24,100000.0\n"}

    def reset():
        for f in files + [G.TICKETS / "2026-11-27.csv"]:
            if f.exists():
                f.unlink()
        for f, txt in seed.items():
            f.write_text(txt, encoding="utf-8")

    def run(last, now, patch_ok=False):
        reset()
        G.download = lambda tickers, **k: _fr_px(last)
        G.make_tickets = lambda params, rules: ("2026-11-27", tickets)
        G.meta = lambda t: {"sector": "Tech" if t == "AAA" else "Energy", "earnings": None}
        FR.check = (lambda px, s, h: {**orig_check(px, s, h, now), "status": "ok"}) if patch_ok else \
                     (lambda px, s, h: orig_check(px, s, h, now))
        G.main()
        return {str(f): (f.read_bytes() if f.exists() else None) for f in files + [G.TICKETS / "2026-11-27.csv"]}

    try:
        # 11-28 KST 재현: SPY 마지막 봉 11-25, 기대 11-27 → 장부 그대로, gate_log·티켓 없음, data_status 1줄
        got = run("2026-11-25", datetime(2026, 11, 27, 20, 14, tzinfo=ET))
        assert got[str(G.BOOK)] == seed[G.BOOK].encode() and got[str(G.EQUITY)] == seed[G.EQUITY].encode(), "장부가 바뀜"
        assert got[str(G.LOG)] is None and got[str(G.STATE)] is None and got[str(G.TICKETS / "2026-11-27.csv")] is None
        st = pd.read_csv(FR.STATUS)
        assert len(st) == 1 and st.iloc[0]["status"] == "시세 없음" and st.iloc[0]["spy_last"] == "2026-11-25", st
        assert "시세 없음" in FR.today_line(FR.STATUS, pd.Timestamp(st.iloc[0]["run_utc"]).tz_convert("Asia/Seoul").strftime("%Y-%m-%d"))
        # 값이 다 온 날: 검사가 있을 때와 '항상 ok' 로 바꿔 끈 때의 결과가 바이트 같음 (gate_state 의 실행 시각 줄만 뺌)
        now = datetime(2026, 11, 27, 20, 14, tzinfo=ET)
        a, b = run("2026-11-27", now), run("2026-11-27", now, patch_ok=True)
        strip = lambda x: None if x is None else b"\n".join(l for l in x.split(b"\n") if b"updated_utc" not in l)
        assert all(strip(a[k]) == strip(b[k]) for k in a), [k for k in a if strip(a[k]) != strip(b[k])]
        assert a[str(FR.STATUS)] is None, "정상인 날 data_status 가 생김"
        assert a[str(G.LOG)] is not None and b"2026-11-27" in a[str(G.LOG)], "정상인 날 판정이 안 됨"
    finally:
        for k, v in orig.items():
            setattr(G, k, v)
        FR.check = orig_check
        for f in files + [G.TICKETS / "2026-11-27.csv"]:
            if f.exists():
                f.unlink()


@case("23시간 거래 대비: ET 22:00 실행에서 야후가 다음 거래일 미완성 봉을 줘도 무시 — 판정 늦음 아님·진입 없음 (freshness.drop_future · features.settle_asof)")
def _():
    import numpy as np
    import freshness as FR
    import features as F
    ET = ZoneInfo("America/New_York")
    now = datetime(2026, 12, 7, 22, 0, tzinfo=ET)          # 월 12-07 밤 22:00 ET (= 화 12:00 KST), 야간 세션 1시간 뒤
    px = _fr_px("2026-12-08")                               # 야후가 12-08(화) 봉을 미리 줌 (야간 체결 몇 시간 치)
    px2, cut = FR.drop_future(px, now)
    assert sorted(cut) == ["AAA", "BBB", "SPY"] and all(df.index[-1] == pd.Timestamp("2026-12-07") for df in px2.values()), cut
    r = FR.check(px2, "2026-12-07", True, now)
    assert r["status"] == "ok" and r["spy_last"] == "2026-12-07", r          # 빼지 않으면 '판정 늦음' 오발동
    assert FR.check(px, "2026-12-07", True, now)["status"] == "판정 늦음"     # (빼기 전 = 고칠 대상 재현)
    # 진입은 신호 다음 거래일 시가 → 12-08 봉이 빠졌으므로 이 실행에선 진입할 봉이 없음
    assert pd.Timestamp("2026-12-08") not in px2["AAA"].index
    # 보통 날(ET 18:47, 뒤 날짜 봉 없음)은 아무것도 안 뺌 → 결과 그대로
    same, none = FR.drop_future(_fr_px("2026-12-07"), datetime(2026, 12, 7, 18, 47, tzinfo=ET))
    assert none == [] and all(same[t].equals(_fr_px("2026-12-07")[t]) for t in same)
    # 특징표: 같은 상황에서 기준일을 12-08 로 앞당기지 않음
    idx = pd.bdate_range("2026-01-02", "2026-12-08")
    cols = pd.MultiIndex.from_product([["Close", "High", "Low", "Volume"], ["AAA", "SPY"]])
    fr = pd.DataFrame(np.tile(np.linspace(100, 120, len(idx))[:, None], (1, 8)), index=idx, columns=cols)
    c, h, l, v, asof, lag = F.settle_asof(fr["Close"], fr["High"], fr["Low"], fr["Volume"], now)
    assert asof == "2026-12-07" and lag is None and c.index[-1] == pd.Timestamp("2026-12-07"), (asof, lag)


@case("장중 실행 방지: 확정 전 오늘 일봉으로 진입·청산·자산 기록 안 함 (gate.drop_unsettled)")
def _():
    import gate as G
    ET = ZoneInfo("America/New_York")
    idx = pd.to_datetime(["2026-11-03", "2026-11-04", "2026-11-05"])
    mk = lambda o: pd.DataFrame({"Open": o, "High": [x + 1 for x in o], "Low": [x - 1 for x in o], "Close": o, "Volume": 1}, index=idx)
    px = {"AAA": mk([100.0, 100.0, 120.0]), "SPY": mk([500.0, 500.0, 500.0])}   # 11-05 봉 = 장중 임시 값
    cut_px, cut = G.drop_unsettled(px, datetime(2026, 11, 5, 9, 39, tzinfo=ET))
    assert set(cut) == {"AAA", "SPY"} and cut_px["AAA"].index[-1] == pd.Timestamp("2026-11-04")
    assert G.drop_unsettled(px, datetime(2026, 11, 5, 16, 29, tzinfo=ET))[1]            # 마감 직후도 아직 확정 전
    for now in (datetime(2026, 11, 5, 16, 30, tzinfo=ET), datetime(2026, 11, 5, 18, 30, tzinfo=ET),
                datetime(2026, 11, 6, 3, 0, tzinfo=ET)):                                # 확정 후·다음 날 새벽: 그대로
        same, c = G.drop_unsettled(px, now)
        assert not c and same["AAA"].index[-1] == pd.Timestamp("2026-11-05"), now
    rules = {"risk": {"stop_atr": 1.5, "risk_per_trade_pct": 0.5, "max_position_pct": 15, "reward_risk": 2.0}, "account_usd": 100000}
    def book():
        b = pd.DataFrame([{c: None for c in G.BOOK_COLS} | {"id": "x", "ticker": "AAA", "signal_date": "2026-11-04",
                                                         "status": "pending", "risk_scale": 1.0}], columns=G.BOOK_COLS)
        return b.astype(object)
    b1 = G.update_book(book(), cut_px, rules, 10)
    assert b1.loc[0, "status"] == "pending", b1.loc[0].to_dict()                         # 장중: 진입 대기 그대로
    eq = G.equity_curve(b1, cut_px, 100000)
    assert "2026-11-05" not in set(eq["date"]), eq                                       # 장중: 오늘 자산 줄 없음
    b2 = G.update_book(book(), px, rules, 10)
    assert b2.loc[0, "status"] == "open" and b2.loc[0, "entry_date"] == "2026-11-05" and float(b2.loc[0, "entry"]) == 120.0


@case("시세 빠짐: 직전 확정 종가로 평가 + 경고 목록 (gate.equity_curve, gate.px_missing)")
def _():
    import gate as G
    idx = pd.to_datetime(["2026-11-05", "2026-11-06", "2026-11-09"])
    mk = lambda c, i=idx: pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1}, index=i[:len(c)])
    row = lambda t, last: {c: None for c in G.BOOK_COLS} | {"id": t, "ticker": t, "signal_date": "2026-11-04", "status": "open",
                                                           "entry_date": "2026-11-05", "entry": 100.0, "stop": 1.0, "target": 999.0,
                                                           "shares": 10.0, "risk_usd": 1.0, "last": last}
    book = pd.DataFrame([row("AAA", 110.0), row("BBB", 105.0), row("CCC", 107.0)], columns=G.BOOK_COLS).astype(object)
    full = {"SPY": mk([1.0, 1.0, 1.0]), "AAA": mk([100.0, 110.0, 120.0]), "BBB": mk([100.0, 105.0, 90.0]), "CCC": mk([100.0, 107.0, 103.0])}
    assert G.px_missing(book, full) == []
    assert list(G.equity_curve(book, full, 100000)["equity"]) == [100000.0, 100220.0, 100130.0]
    px = dict(full, BBB=mk([100.0, 105.0]))   # BBB: 최신 거래일(11-09) 봉 없음 → 11-06 종가 105
    del px["CCC"]                              # CCC: 시세를 아예 못 받음 → 장부의 직전 현재가 107
    m = {x["ticker"]: x for x in G.px_missing(book, px)}
    assert set(m) == {"BBB", "CCC"} and m["BBB"]["asof"] == "2026-11-06" and m["BBB"]["price"] == 105.0, m
    assert m["CCC"]["asof"] is None and m["CCC"]["price"] == 107.0, m
    eq = G.equity_curve(book, px, 100000)
    assert float(eq["equity"].iloc[-1]) == 100000 + 200 + 50 + 70, eq   # 예전: BBB·CCC 평가손익이 통째로 빠져 100,200


@case("경고: 애널리스트 추천 없음 → 이전 날짜 추천 / 아예 안 쓴 날만 (dashboard.desk_lag)")
def _():
    import dashboard as D
    cand, st = Path("desk/candidates"), Path("ledger/gate_state.json")
    keep = st.read_text(encoding="utf-8") if st.exists() else None
    # 앞선 시험이 오늘 날짜 기준으로 남긴 후보 파일은 잠시 치운다 (날짜가 바뀌면 결과가 달라지던 문제, 2026-11-12)
    left = {f: f.read_bytes() for f in cand.glob("*.csv")}
    for f in left:
        f.unlink()
    made = []
    def put(d):
        f = cand / f"{d}-analyst-desk.csv"
        f.write_text("date,dept,ticker,score\n" + f"{d},analyst-desk,AAA,50\n", encoding="utf-8")
        made.append(f)
    try:
        st.write_text(json.dumps({"signal_date": "2026-11-06"}), encoding="utf-8")
        assert (D.desk_lag() or {}).get("used", "x") is None                                  # 추천 파일이 하나도 없음 → 아예 안 씀
        put("2026-11-09")
        st.write_text(json.dumps({"signal_date": "2026-11-10"}), encoding="utf-8")
        assert D.desk_lag() == {"signal": "2026-11-10", "used": "2026-11-09"}, D.desk_lag()   # 11-10 추천 없음 → 11-09 사용
        put("2026-11-10")
        assert D.desk_lag() is None                                                            # 그날 추천 있음 → 경고 없음
        ea = cand / "earnings-ai.csv"
        ea_keep = ea.read_text(encoding="utf-8") if ea.exists() else None
        ea.write_text("date,dept,ticker,score\n2026-11-13,earnings-ai,BBB,1\n", encoding="utf-8")
        st.write_text(json.dumps({"signal_date": "2026-11-13"}), encoding="utf-8")
        assert D.desk_lag() == {"signal": "2026-11-13", "used": None, "only": "실적 AI"}, D.desk_lag()  # 3거래일 늦음 → 아예 안 씀
        ea.write_text(ea_keep, encoding="utf-8") if ea_keep is not None else ea.unlink()
        st.write_text(json.dumps({"signal_date": "2026-11-11"}), encoding="utf-8")
        put("2026-11-12")                                                                      # 신호일보다 뒤 날짜는 무시
        assert D.desk_lag() == {"signal": "2026-11-11", "used": "2026-11-10"}, D.desk_lag()
    finally:
        for f in made:
            f.unlink(missing_ok=True)
        for f, b in left.items():
            f.write_bytes(b)
        st.write_text(keep, encoding="utf-8") if keep is not None else st.unlink()


@case("대시보드: 공개 자료에 토큰 칸이 있으면 게시 중단, 갱신 버튼·토큰 경로 없음 (dashboard.assert_no_tokens)")
def _():
    import dashboard as D
    D.assert_no_tokens({"trigger": None, "tokens": [{"date": "x"}], "a": [{"b": {"name": "ok"}}]})
    for bad in ({"token": "t"}, {"trigger": {"token": "t"}}, {"x": [{"refresh_token": "t"}]}, {"GH_TOKEN": "t"}):
        try:
            D.assert_no_tokens(bad)
        except SystemExit:
            continue
        raise AssertionError(f"토큰 칸을 못 잡음: {list(bad)}")
    src = (REPO / "scripts" / "dashboard.py").read_text(encoding="utf-8")
    assert "DASHBOARD_TRIGGER_TOKEN" not in src and "def trigger_info" not in src
    tpl = (REPO / "dashboard" / "template.html").read_text(encoding="utf-8")
    assert "/dispatches" not in tpl and "Authorization" not in tpl and "refreshNow" not in tpl


@case("대시보드: 모든 구역 함수에 @section 보호 장치 (dashboard.build)")
def _():
    # 2026-11-11 PR #32 실수 재발 방지: gate() 의 @section 이 다른 함수로 옮겨가 게이트 구역 오류가 페이지 전체를 막을 수 있었다.
    # 구역 목록은 build() 가 만드는 사전에서 자동으로 읽는다 → 새 구역이 생겨도 따로 고칠 필요 없음.
    import ast
    import dashboard as D
    src = (REPO / "scripts" / "dashboard.py").read_text(encoding="utf-8")
    fns = {n.name: n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}
    NOT_SECTION = {"trigger"}   # '지금 갱신' 버튼 정보 — 화면 구역이 아님 (없으면 None)
    sections = {}
    for node in ast.walk(fns["build"]):
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and isinstance(v, ast.Call) and isinstance(v.func, ast.Name) \
                        and v.func.id in fns and k.value not in NOT_SECTION:
                    sections[k.value] = v.func.id
    assert len(sections) >= 10, f"build() 에서 구역을 못 찾음: {sections}"
    deco = lambda f: [ast.unparse(d) for d in fns[f].decorator_list]
    missing = [f for f in sections.values() if "section" not in deco(f)]
    assert not missing, f"@section 빠진 구역 함수: {missing}"
    # 실제로 감싸졌는지 (불러온 함수가 보호 장치의 wrap 인지)
    unwrapped = [f for f in sections.values() if getattr(D, f).__code__.co_name != "wrap"]
    assert not unwrapped, f"보호 장치로 감싸지지 않은 구역 함수: {unwrapped}"
    # 구역이 아닌 함수에 @section 이 붙었으면 실패 (자리를 잘못 옮긴 흔적 — PR #32 의 desk_lag)
    stray = [f for f in fns if "section" in deco(f) and f not in sections.values()]
    assert not stray, f"구역이 아닌 함수에 @section: {stray} (원래 붙어 있어야 할 구역 함수에서 빠졌는지 확인)"


@case("무결성 점검: 범위 밖 진입가·시가 차이·시세 빠짐·멈춘 시세 (integrity_check.check)")
def _():
    import gate as G
    import integrity_check as I
    rules = {"costs": {"slippage_bps": 10, "start_date": "2026-11-10"}}
    idx = pd.to_datetime(["2026-11-04", "2026-11-05", "2026-11-06"])
    bar = lambda o, h, l, c: {"Open": o, "High": h, "Low": l, "Close": c, "Volume": 1}
    df = lambda rows, i=idx: pd.DataFrame(rows, index=i[:len(rows)])
    px = {"SPY": df([bar(1, 1, 1, 1)] * 3),
          "BAD": df([bar(40, 40.2, 38.5, 39), bar(39.85, 39.85, 37.6, 37.7), bar(37.5, 38.2, 36.8, 37.9)]),   # 전날 시가로 매수 (가짜 값, 오류 거래와 같은 꼴)
          "OFF": df([bar(10, 10, 10, 10), bar(100, 104, 96, 101), bar(101, 102, 100, 101.5)]),            # 범위 안이지만 시가와 2% 차이
          "OK": df([bar(10, 10, 10, 10), bar(20, 21, 19, 20.5), bar(20.5, 21, 20, 20.7)]),
          "STALE": df([bar(10, 10, 10, 10), bar(30, 31, 29, 30), bar(30, 31, 29, 30)]),                   # 종가가 전날과 같음
          "GAP": df([bar(10, 10, 10, 10), bar(40, 41, 39, 40)])}                                         # 최신일(11-06) 봉 없음
    row = lambda t, e, st="open", xd=None, x=None: {c: None for c in G.BOOK_COLS} | {
        "id": t, "ticker": t, "status": st, "entry_date": "2026-11-05", "entry": e, "exit_date": xd, "exit": x, "exit_reason": "손절"}
    book = pd.DataFrame([row("BAD", 40.0, "closed", "2026-11-05", 38.0), row("OFF", 102.0), row("OK", 20.0),
                         row("STALE", 30.0), row("GAP", 40.0)], columns=G.BOOK_COLS).astype(object)
    got = {(x["ticker"], x["kind"]) for x in I.check(book, px, rules)}
    want = {("BAD", "진입가가 그날 범위 밖"), ("OFF", "진입가 ≠ 그날 시가 (0.5% 초과)"),
            ("STALE", "종가가 전날과 똑같음"), ("GAP", "보유 종목 시세 빠짐")}
    assert got == want, got
    assert I.telegram_text("2026-11-06", []) is None and "이상 4건" in I.telegram_text("2026-11-06", I.check(book, px, rules))
    # 비용 적용일 이후 체결은 비용을 되돌려 비교 (시가 20 → 장부 20.02 는 정상)
    book2 = pd.DataFrame([row("OK", 20.02)], columns=G.BOOK_COLS).astype(object)
    book2.loc[0, "entry_date"] = "2026-11-06"
    px2 = {"SPY": px["SPY"], "OK": df([bar(10, 10, 10, 10), bar(20, 21, 19, 20.5), bar(20, 21, 19.5, 20.6)])}
    assert I.check(book2, px2, rules) == [], I.check(book2, px2, rules)


@case("성과 귀속: 부서·애널리스트별, 비용 반영, 표본 적음, 오류 거래 따로 (attribution.build)")
def _():
    import gate as G
    import attribution as A
    rules = {"costs": {"slippage_bps": 10, "start_date": "2026-11-10"}}
    row = lambda i, t, d, st, e, sh, pnl=None, x=None, xd=None, last=None, ed="2026-11-10": {c: None for c in G.BOOK_COLS} | {
        "id": i, "ticker": t, "signal_date": "2026-11-09", "status": st, "entry_date": ed, "entry": e, "shares": sh,
        "pnl_usd": pnl, "exit": x, "exit_date": xd, "last": last, "depts": d}
    book = pd.DataFrame([
        row("a", "AAA", "earnings-ai", "closed", 100.0, 10, 50.0, 105.0, "2026-11-11"),           # 비용 이미 반영된 체결
        row("b", "BBB", "earnings-ai, analyst-desk", "closed", 50.0, 10, -20.0, 48.0, "2026-11-11"),
        row("c", "CCC", "analyst-desk", "open", 20.0, 5, last=22.0),
        row("d", "DDD", "analyst-desk", "open", 30.0, 2),                                         # 현재가 없음
        row("2026-11-04-ERR", "ERR", "swing-lab", "closed", 40.0, 100, -200.0, 38.0, "2026-11-05", ed="2026-11-05"),
    ], columns=G.BOOK_COLS).astype(object)
    agents = Path("desk/agents"); agents.mkdir(parents=True, exist_ok=True)
    f = agents / "2026-11-09.csv"
    f.write_text("date,dept,status,ticker,score,reason\n2026-11-09,value-v1,incumbent,BBB,80,x\n2026-11-09,news-v1,incumbent,BBB,70,x\n"
                 "2026-11-09,value-v1,incumbent,CCC,60,x\n2026-11-09,fundamental-v1,shadow,DDD,90,x\n", encoding="utf-8")
    try:
        A.FLAGGED = {"2026-11-04-ERR": "매수가 오류"}   # 실제 목록은 비공개 저장소 자료 — 시험은 가짜 id 로
        r = A.build(book, rules)
        d = {x["key"]: x for x in r["depts"]}
        assert d["earnings-ai"]["n"] == 2 and d["earnings-ai"]["win_pct"] == 50.0 and d["earnings-ai"]["pf"] == 2.5, d["earnings-ai"]
        assert d["analyst-desk"]["n"] == 1 and d["analyst-desk"]["n_open"] == 2 and d["analyst-desk"]["no_price"] == 1
        assert d["swing-lab"]["n"] == 0 and d["chart-ai"]["n"] == 0 and all(x["small"] for x in r["depts"])   # 오류 거래(ERR)는 본 표에서 빠짐
        assert r["total"]["n"] == 2 and r["total"]["realized"] == 30.0                    # 여러 부서 거래도 합계는 한 번만
        c = d["analyst-desk"]
        assert abs(c["unrealized"] - ((22 - 20) * 5 - 22 * 5 * 0.001 + (0 - 30 * 2 * 0.001))) < 1e-6, c   # 보유: 매도 비용까지 뺌
        assert c["value"] == 22 * 5 + 30 * 2 and c["cost"] == 20 * 5 + 30 * 2                 # 현재가 없으면 매수가로 평가
        a = {x["key"]: x for x in r["analysts"]}
        assert a["value-v1"]["n"] == 1 and a["value-v1"]["n_open"] == 1 and a["news-v1"]["n"] == 1
        assert "fundamental-v1" not in a and "(기록 없음)" in a                              # 섀도 애널리스트는 귀속 안 함
        assert [x["ticker"] for x in r["flagged"]] == ["ERR"]
        rrc = r["flagged"][0]["pnl"]                                                          # 11-10 전 체결 → 비용 더 뺌
        assert abs(rrc - (-200.0 - 40.0 * 100 * 0.001 - 38.0 * 100 * 0.001)) < 0.01, rrc
        assert "기록 전용" in A.to_markdown(r) and "표본 적음" in A.to_markdown(r)
    finally:
        f.unlink()


@case("주간 요약 분류: 정기/일회성 (weekly_summary.is_ops)")
def _():
    import weekly_summary as W
    assert W.is_ops("ai-securities", {"event": "workflow_dispatch", "path": ".github/workflows/score.yml"})
    assert not W.is_ops("chart-ai", {"event": "workflow_dispatch", "path": ".github/workflows/rule-backtest.yml"})
    assert W.is_ops("chart-ai", {"event": "schedule", "path": ".github/workflows/x.yml"})


@case("텔레그램 보고 형식 (telegram_report.render)")
def _():
    import telegram_report as T
    out = T.render("# 결론 <ok>\n✅ 자동 머지: #1 a&b")
    assert out == "<b>결론 &lt;ok&gt;</b>\n✅ 자동 머지: #1 a&amp;b", out
    assert T.render("한 줄") == "<b>한 줄</b>"


@case("일일 업무 중복 막기·지연 감시 (daily_guard.should_skip·missing_today)")
def _():
    import daily_guard as G
    ok = {"id": 1, "created_at": "2026-11-24T03:00:00Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch"}
    bad = {"id": 2, "created_at": "2026-11-24T01:00:00Z", "status": "completed", "conclusion": "failure", "event": "schedule"}
    prev = {"id": 3, "created_at": "2026-11-23T03:00:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}
    own = {"id": 9, "created_at": "2026-11-24T05:00:00Z", "status": "in_progress", "conclusion": None, "event": "schedule"}
    assert G.should_skip([ok, own], "2026-11-24", 9, "schedule")[0]                 # 수동 성공 뒤 늦은 예약 → 건너뜀
    assert not G.should_skip([ok, own], "2026-11-24", 9, "workflow_dispatch")[0]    # 수동은 항상 실행
    assert not G.should_skip([bad, prev, own], "2026-11-24", 9, "schedule")[0]      # 오늘 실패만/어제 성공 → 실행
    assert not G.should_skip([dict(ok, id=9)], "2026-11-24", 9, "schedule")[0]      # 자기 자신은 안 셈
    run = dict(ok, status="in_progress", conclusion=None)
    assert G.should_skip([], "2026-11-24", 9, "external", "")[0]                     # 외부 호출은 AUTORUN 꺼지면 건너뜀
    assert G.should_skip([ok, own], "2026-11-24", 9, "external", "true")[0]          # 오늘 성공 있으면 건너뜀
    assert G.should_skip([run, own], "2026-11-24", 9, "external", "true")[0]         # 오늘 도는 중이면 건너뜀
    assert not G.should_skip([bad, prev, own], "2026-11-24", 9, "external", "true")[0]  # 실패만 있으면 실행
    assert not G.should_skip([run, own], "2026-11-24", 9, "schedule")[0]             # 예약 동작은 그대로
    late = dict(ok, created_at="2026-11-23T23:50:00Z")                              # UTC 전날이지만 KST 로는 오늘
    assert G.should_skip([late], "2026-11-24", 9, "schedule")[0]
    assert G.missing_today([prev], "2026-11-24") and not G.missing_today([prev, own], "2026-11-24")


@case("지연 감시는 이미 지난 예약일만 본다 (daily_guard.watch_day·missing_since, 12-02 04:15 오탐)")
def _():
    import daily_guard as G
    from datetime import datetime
    kst = lambda s: datetime.fromisoformat(s + "+09:00")
    assert G.watch_day(kst("2026-12-02T04:15")) == "2026-12-01"   # 수 04:15 = 예약 전 → 화요일 몫을 봄 (오탐 재현)
    assert G.watch_day(kst("2026-12-02T08:46")) == "2026-12-01"
    assert G.watch_day(kst("2026-12-02T08:47")) == "2026-12-02"
    assert G.watch_day(kst("2026-12-01T11:13")) == "2026-12-01"   # 제때 돈 감시 → 그날
    assert G.watch_day(kst("2026-12-06T11:13")) == "2026-12-05"   # 일요일 → 토요일
    assert G.watch_day(kst("2026-12-08T07:00")) == "2026-12-05"   # 화 07:00 → 토요일 (일·월 예약 없음)
    assert G.watch_day(datetime.fromisoformat("2026-12-01T19:15:51+00:00")) == "2026-12-01"  # 실제 늦은 감시 실행 시각(UTC)
    tue = {"id": 5, "created_at": "2026-12-01T12:19:41Z", "status": "completed", "conclusion": "success", "event": "schedule"}
    sat = {"id": 4, "created_at": "2026-11-28T05:00:10Z", "status": "completed", "conclusion": "success", "event": "schedule"}
    assert not G.missing_since([tue, sat], "2026-12-01")           # 12-02 04:15 상황 → 알림 없음
    assert G.missing_since([sat], "2026-12-01")                     # 화요일 실행이 정말 없으면 알림
    over = dict(tue, created_at="2026-12-01T16:30:00Z")            # 예약일 다음날 01:30 KST 에 만들어진 늦은 실행도 셈
    assert not G.missing_since([over], "2026-12-01")


@case("주간 요약 경고: 애널리스트 응답 길이가 상한 80% 초과일 때만 (weekly_summary.analyst_len_warning)")
def _():
    import yaml
    from datetime import timezone
    import weekly_summary as W
    cap = yaml.safe_load(Path("firm/limits.yaml").read_text(encoding="utf-8"))["ai"]["max_tokens"]
    since = datetime(2026, 11, 3, tzinfo=timezone.utc)
    u = Path("ledger/api_usage.csv")
    keep = u.read_text(encoding="utf-8") if u.exists() else None
    head = "timestamp_utc,job,model,input_tokens,output_tokens\n"
    try:
        # 80% 딱 맞음·기간 밖 긴 응답·애널리스트 아닌 작업 → 경고 없음
        u.write_text(head + f"2026-11-09 03:09,analyst:value-v1,m,9000,{int(cap * 0.8)}\n"
                     f"2026-11-01 03:09,analyst:value-v1,m,9000,{cap}\n2026-11-09 03:09,improve,m,9000,{cap}\n", encoding="utf-8")
        assert W.analyst_len_warning(since) is None
        u.write_text(head + f"2026-11-09 03:09,analyst:value-v1,m,9000,100\n"
                     f"2026-11-10 00:01,analyst:fundamental-v1,m,9000,{int(cap * 0.8) + 1}\n", encoding="utf-8")
        w = W.analyst_len_warning(since)
        assert w and "fundamental-v1" in w and "11-10" in w and "오류 아님" in w, w
    finally:
        u.write_text(keep, encoding="utf-8") if keep is not None else u.unlink()


@case("연구 판정: 기준 기계 판정·보류 구간 날짜 금지 (autoloop.research)")
def _():
    from autoloop import research as RS
    rule = [{"metric": "mdd_ratio", "op": "<=", "value": 1.0}, {"metric": "cagr_diff_pp", "op": ">=", "value": -2.0}]
    assert RS.judge({"mdd_ratio": 0.9, "cagr_diff_pp": -1.0}, rule)[0]
    assert not RS.judge({"mdd_ratio": 1.1, "cagr_diff_pp": -1.0}, rule)[0]
    assert not RS.judge({"mdd_ratio": 0.9}, rule)[0]   # 지표 빠지면 불합격
    assert RS.BANNED.search("import subprocess\n") and not RS.BANNED.search("import pandas as pd\n")
    for bad in ("import yfinance as yf\n", "P = K.download(t, s, True)\n", "x = pickle.load(f)\n", "u = K.get_sp500()\n"):
        assert RS.BANNED.search(bad), bad   # 실험 코드는 데이터를 직접 받지 못함


@case("연구 데이터 자르기: 연구 구간 끝 이후 없음 (autoloop.datasets.clip)")
def _():
    import numpy as np
    from autoloop import datasets
    idx = pd.bdate_range("2015-01-02", "2025-12-31")
    P = {k: pd.DataFrame({"SPY": np.arange(len(idx), dtype=float)}, index=idx) for k in ("Open", "High", "Low", "Close", "Volume")}
    r = datasets.clip(P, {"start": "2016-01-01", "end": "2022-12-31"})
    assert r["Close"].index.max() <= pd.Timestamp("2022-12-31") and r["Close"].index.min() == idx[0]
    h = datasets.clip(P, {"start": "2023-01-01", "end": "latest"})
    assert (h["Close"].index < pd.Timestamp("2023-01-01")).sum() == datasets.WARMUP


@case("경보 기준값·루프 상태는 보호 파일 (autoloop.common.PROTECTED)")
def _():
    from autoloop import common as C
    prot, _ = C.screen_changes([{"filename": "ops/autoloop.json", "patch": '+ "shadow_dd_pct": -10.0'}])
    assert prot == ["ops/autoloop.json"], prot
    from autoloop import finalize as F
    assert C.match("ops/autoloop.json", F.DISCARD)   # 점검관이 고쳐도 되돌림

@case("가상 장부: 수수료·슬리피지, 적용일, 현재 평가액 기준 수량 (gate.update_book)")
def _():
    import gate as G
    idx = pd.bdate_range("2026-01-01", periods=30)
    flat = pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0}, index=idx)
    px = {"AAA": flat, "BBB": flat, G.BENCH: flat}
    rules = {"account_usd": 100000, "risk": {"risk_per_trade_pct": 0.5, "stop_atr": 1.5, "reward_risk": 2.0,
                                               "max_position_pct": 15}}
    sig = idx[19].strftime("%Y-%m-%d")

    def book(*rows):
        return pd.DataFrame([{c: None for c in G.BOOK_COLS} | r for r in rows], columns=G.BOOK_COLS).astype(object)

    def run(costs, *extra):
        r = dict(rules, costs=costs) if costs is not None else rules
        return G.update_book(book({"id": "a", "ticker": "AAA", "signal_date": sig, "status": "pending"}, *extra), px, r, 5).iloc[0]

    a = run(None)                                        # 비용 설정 없음 = 예전과 같음
    assert a["entry"] == 100.0 and a["exit"] == 100.0 and a["pnl_usd"] == 0.0, dict(a)
    assert a["shares"] == 150, a["shares"]               # 한 종목 15% 한도: 100000×15%÷100
    b = run({"slippage_bps": 10})                        # 매수 0.10% 비싸게, 매도 0.10% 싸게
    assert b["entry"] == 100.1 and b["exit"] == 99.9, dict(b)
    assert b["stop"] == a["stop"] and b["pnl_usd"] < 0
    c = run({"slippage_bps": 10, "start_date": "2027-01-01"})   # 적용일 전 체결은 비용 없음
    assert c["entry"] == 100.0 and c["exit"] == 100.0
    lost = {"id": "b", "ticker": "BBB", "signal_date": idx[9].strftime("%Y-%m-%d"), "status": "closed",
            "entry_date": idx[10].strftime("%Y-%m-%d"), "entry": 100.0, "shares": 100, "risk_usd": 500,
            "exit_date": idx[12].strftime("%Y-%m-%d"), "exit": 0.0, "pnl_usd": -10000.0}
    d = run(None, lost)                                  # 평가액 9만 달러 → 수량도 10% 줄어듦
    assert d["shares"] == 135, d["shares"]


@case("게이트 성적: 총 수익률·CAGR·MDD (gate.perf_stats)")
def _():
    import gate as G
    r = G.perf_stats([99000, 101000, 100500, 102000], 100000)   # 4거래일
    assert r["days"] == 4 and r["total_ret_pct"] == 2.0, r
    assert r["mdd_pct"] == -1.0, r                               # 시작 값(10만)도 고점으로 침
    assert r["cagr_pct"] == round((1.02 ** 63 - 1) * 100, 1), r  # 252÷4 = 63배 기간
    assert G.perf_stats([], 100000)["total_ret_pct"] is None
    assert r["calmar"] == round(r["cagr_pct"] / 1.0, 2) or abs(r["calmar"] - r["cagr_pct"]) < 0.1, r   # CAGR ÷ |MDD 1%|
    book = pd.DataFrame([{"status": "closed", "pnl_usd": p, "r_multiple": p / 500} for p in (600.0, 400.0, -500.0)]
                        + [{"status": "open", "pnl_usd": None, "r_multiple": None}])
    t = G.trade_stats(book)
    assert t["n"] == 3 and t["win_pct"] == 66.7 and t["payoff"] == 1.0 and t["profit_factor"] == 2.0, t


@case("리허설: 시장 국면별 성과 — 국면별 수익을 곱하면 전체 (rehearsal.by_market)")
def _():
    import numpy as np
    import rehearsal as R
    idx = pd.bdate_range("2025-01-01", periods=400)
    up = np.linspace(100, 160, 280)                      # 오르다가
    spy = pd.Series(np.r_[up, np.linspace(160, 110, 120)], index=idx)   # 크게 내림
    mk = R.market_regime(spy)
    assert mk.iloc[100] == "na" and mk.iloc[270] == "up" and mk.iloc[-1] == "down", (mk.iloc[270], mk.iloc[-1])
    days = idx[250:]
    eq = pd.DataFrame({"date": days.strftime("%Y-%m-%d"), "equity": np.linspace(100500, 103000, len(days))})
    book = pd.DataFrame([{"status": "closed", "signal_date": idx[269].strftime("%Y-%m-%d"), "pnl_usd": 300.0, "r_multiple": 0.6},
                         {"status": "closed", "signal_date": idx[-5].strftime("%Y-%m-%d"), "pnl_usd": -500.0, "r_multiple": -1.0}])
    rows = R.by_market(book, eq, spy, 100000)
    by = {r["market"]: r for r in rows}
    assert by["상승"]["trades"] == 1 and by["하락"]["trades"] == 1 and by["하락"]["win_pct"] == 0.0, rows
    assert sum(r["days"] for r in rows) == len(days), rows
    tot = 1.0
    for r in rows:
        tot *= 1 + (r["return_pct"] or 0) / 100
    assert abs((tot - 1) * 100 - 3.0) < 0.05, tot



@case("특징표: 야후가 '오늘' 줄을 값 없이 주면 그 날짜 파일을 만들지 않음 — 기준일은 값이 있는 마지막 날 (features.settle_asof)")
def _():
    import numpy as np
    import features as F
    calls = []
    idx = pd.bdate_range(end="2026-11-27", periods=260)          # 마지막 줄 11-27 은 값 없음 (11-28 01:15 UTC 실행 재현)
    cols = pd.MultiIndex.from_product([["Close", "High", "Low", "Volume"], ["AAA", "SPY"]])
    frame = pd.DataFrame(np.tile(np.linspace(100, 120, len(idx))[:, None], (1, 8)), index=idx, columns=cols)
    full = frame.copy()
    frame.iloc[-1] = np.nan
    prev_day = idx[-2].strftime("%Y-%m-%d")
    old_dl, old_ex, old_uni = F.yf.download, F.extras, F.load_universe
    F.extras = lambda t: (calls.append(t), ({"pe": 1.0, "rev_yoy": 1.0}, ["기사"]))[1]
    F.load_universe = lambda: ["AAA"]
    out = Path("desk/features"); out.mkdir(parents=True, exist_ok=True)
    try:
        c, h, l, v, asof, lag = F.settle_asof(frame["Close"], frame["High"], frame["Low"], frame["Volume"])
        assert asof == prev_day and lag == "2026-11-27", (asof, lag)
        assert c.index[-1] == idx[-2] and len(h) == len(l) == len(v) == len(c), "값 없는 줄이 남음"
        _, _, _, _, asof2, lag2 = F.settle_asof(full["Close"], full["High"], full["Low"], full["Volume"])
        assert asof2 == "2026-11-27" and lag2 is None, "값이 다 있으면 예전과 같아야 함"
        F.yf.download = lambda *a, **k: frame
        F.main()
        assert not (out / "2026-11-27.csv").exists(), "값 없는 날짜 이름으로 파일을 만듦"
        got = pd.read_csv(out / f"{prev_day}.csv")
        assert abs(float(got.loc[0, "close"]) - round(float(full["Close"]["AAA"].iloc[-2]), 2)) < 1e-9, "기준일 종가가 아님"
        fixed = (out / f"{prev_day}.csv").read_bytes()
        calls.clear()
        F.main()                                                   # 같은 상황 재실행 → 확정 파일 그대로, 다시 받지 않음
        assert (out / f"{prev_day}.csv").read_bytes() == fixed and calls == [], calls
        F.yf.download = lambda *a, **k: full                       # 값이 온 뒤 실행 → 11-27 파일을 제 값으로 씀
        F.main()
        got27 = pd.read_csv(out / "2026-11-27.csv")
        assert abs(float(got27.loc[0, "close"]) - round(float(full["Close"]["AAA"].iloc[-1]), 2)) < 1e-9
    finally:
        F.yf.download, F.extras, F.load_universe = old_dl, old_ex, old_uni
        for f in list(out.glob("2026-11-27*")) + list(out.glob(f"{prev_day}*")):
            f.unlink()


@case("특징표: 휴장일(11-26) 실행이 이미 확정된 11-25 파일을 덮어쓰지 않음 · 장부 불변 · 새 날짜는 그대로 씀 (features.already_fixed)")
def _():
    import numpy as np
    import features as F
    calls = []
    idx = pd.bdate_range(end="2026-11-25", periods=260)          # 11-26 휴장 → 마지막 봉은 11-25
    cols = pd.MultiIndex.from_product([["Close", "High", "Low", "Volume"], ["AAA", "SPY"]])
    frame = pd.DataFrame(np.tile(np.linspace(100, 120, len(idx))[:, None], (1, 8)), index=idx, columns=cols)
    old_dl, old_ex, old_uni = F.yf.download, F.extras, F.load_universe
    F.yf.download = lambda *a, **k: frame
    F.extras = lambda t: (calls.append(t), ({"pe": 1.0, "rev_yoy": 1.0}, ["새 기사"]))[1]
    F.load_universe = lambda: ["AAA"]
    out = Path("desk/features"); out.mkdir(parents=True, exist_ok=True)
    ledger = {n: Path("ledger") / n for n in ("shadow_equity.csv", "shadow_book.csv", "gate_state.json")}
    for n, q in ledger.items():
        q.write_text(f"{n} 기록\n", encoding="utf-8")
    try:
        fixed_csv, fixed_news = b"ticker,close\nAAA,119.9\n", '{"AAA": ["11-25 기사"]}'.encode()
        (out / "2026-11-25.csv").write_bytes(fixed_csv)
        (out / "2026-11-25-news.json").write_bytes(fixed_news)
        before = {n: q.read_bytes() for n, q in ledger.items()}
        F.main()                                                   # 휴장일 실행 재현
        assert (out / "2026-11-25.csv").read_bytes() == fixed_csv, "11-25 특징표가 바뀜"
        assert (out / "2026-11-25-news.json").read_bytes() == fixed_news, "11-25 뉴스가 바뀜"
        assert calls == [], f"확정 파일이 있는데 뉴스·재무를 다시 받음: {calls}"
        assert {n: q.read_bytes() for n, q in ledger.items()} == before, "장부 파일이 바뀜"
        # 새 기준일(파일 없음)은 예전처럼 씀
        for f in out.glob("2026-11-25*"):
            f.unlink()
        F.main()
        assert (out / "2026-11-25.csv").exists() and calls == ["AAA"], calls
        assert "새 기사" in (out / "2026-11-25-news.json").read_text(encoding="utf-8")
        # 사람이 일부러 다시 만들 때만 덮어씀
        (out / "2026-11-25.csv").write_bytes(fixed_csv)
        os.environ["FEATURES_OVERWRITE"] = "1"
        F.main()
        assert (out / "2026-11-25.csv").read_bytes() != fixed_csv, "FEATURES_OVERWRITE=1 인데 안 씀"
    finally:
        os.environ.pop("FEATURES_OVERWRITE", None)
        F.yf.download, F.extras, F.load_universe = old_dl, old_ex, old_uni


@case("자산 기록 날짜별 고정: 지난 날짜 줄은 다시 계산해도 그대로, 새 날짜만 덧붙임 · 같은 날 재실행도 그대로 (gate.freeze_equity)")
def _():
    import gate as G
    p = Path("ledger/shadow_equity_freeze_test.csv")
    # 이미 기록된 장부 (당시 값)
    p.write_text("date,equity\n2026-11-11,100100.0\n2026-11-12,100050.0\n", encoding="utf-8")
    raw = p.read_bytes()
    # 다음 실행: 배당 조정으로 지난 날짜가 낮게 다시 계산됨 + 새 날짜 1개
    recalced = pd.DataFrame({"date": ["2026-11-11", "2026-11-12", "2026-11-13"], "equity": [100090.0, 100040.0, 100020.0]})
    got = G.freeze_equity(recalced, p)
    assert list(got["date"]) == ["2026-11-11", "2026-11-12", "2026-11-13"], got
    assert list(got["equity"]) == [100100.0, 100050.0, 100020.0], got     # 지난 두 줄은 당시 값, 새 줄만 덧붙임
    assert p.read_bytes() == raw, "freeze_equity 가 파일을 직접 바꿈"         # 저장은 main 이 한다
    # 같은 날 재실행 (새 날짜 없음, 값만 다름) → 기존 그대로
    same = pd.DataFrame({"date": ["2026-11-11", "2026-11-12"], "equity": [1.0, 2.0]})
    assert list(G.freeze_equity(same, p)["equity"]) == [100100.0, 100050.0]
    # 파일이 없으면 새 계산 그대로 (첫 실행)
    assert G.freeze_equity(recalced, Path("ledger/없는파일.csv")).equals(recalced)
    # 킬스위치·성적 계산은 고정된 줄로 한다
    ks = G.kill_switch(got, {"account_usd": 100000, "risk": {"daily_loss_halt_pct": 3.0, "weekly_loss_halt_pct": 6.0,
                                                               "max_drawdown_halt_pct": 15.0, "halt_reset_date": None}})
    assert ks["equity"] == 100020.0, ks
    p.unlink()


@case("휴장일 달력: 11-26 휴장·11-27 반일장을 거래일 세기에서 바르게 처리 — 11-26·11-28 실행 재현 (market_calendar)")
def _():
    import market_calendar as MC
    from datetime import date as D
    ET = ZoneInfo("America/New_York")
    assert not MC.is_session("2026-11-26") and MC.is_session("2026-11-27") and MC.is_half_day("2026-11-27")
    # 예전 방식(평일 = 거래일)은 11-26 을 세어 5, 달력은 4 — DIS(청산 11-20 → 신호 11-27) 재진입 금지가 풀리면 안 됨
    assert len(pd.bdate_range("2026-11-20", "2026-11-27")) - 1 == 5
    assert MC.count("2026-11-20", "2026-11-27") == 4
    # 휴장일이 없는 구간은 예전과 같음 (값이 다 온 평소 날 판정 불변)
    for a, b in [("2026-11-03", "2026-11-10"), ("2026-11-10", "2026-11-24"), ("2026-11-24", "2026-11-25")]:
        assert MC.count(a, b) == len(pd.bdate_range(a, b)) - 1, (a, b)
    assert MC.add("2026-11-25", 1) == D(2026, 11, 27) and MC.add("2026-11-20", 11) == D(2026, 12, 8)
    assert (pd.Timestamp("2026-11-20") + pd.offsets.BDay(11)).date() == D(2026, 12, 7)   # 예전 방식은 하루 짧음
    # earnings-ai 신호일 = 진입일 전 거래일: 진입 11-27 → 신호 11-25 (예전 BDay 는 휴장일 11-26)
    assert MC.prev_session("2026-11-27") == D(2026, 11, 25) and MC.prev_session(pd.Timestamp("2026-11-30")) == D(2026, 11, 27)
    # 지금 확정돼 있어야 할 마지막 거래일
    exp = lambda *a: MC.expected_session(datetime(*a, tzinfo=ET))
    assert exp(2026, 11, 25, 20, 0) == D(2026, 11, 25)     # 11-26 KST 실행 재현 (미국 11-25 20:00)
    assert exp(2026, 11, 26, 18, 47) == D(2026, 11, 25)    # 휴장일 저녁
    assert exp(2026, 11, 27, 20, 14) == D(2026, 11, 27)    # 11-28 KST 실행 재현 (반일장 13:00 마감 뒤)
    assert exp(2026, 11, 27, 13, 10) == D(2026, 11, 25)    # 반일장 마감 직후 30분 안은 아직 확정 전
    assert exp(2026, 11, 30, 9, 39) == D(2026, 11, 27)     # 장중
    assert exp(2026, 12, 24, 14, 0) == D(2026, 12, 24) and exp(2026, 12, 25, 18, 47) == D(2026, 12, 24)
    assert exp(2026, 12, 28, 18, 47) == D(2026, 12, 28) and MC.add("2026-12-24", 1) == D(2026, 12, 28)
    # 달력 파일이 없으면 예전 방식(평일 = 거래일)으로 돌아감 — 실행을 멈추지 않음
    empty = MC.load(Path("firm/없는_달력.yaml"))
    assert MC.count("2026-11-20", "2026-11-27", empty) == 5


@case("휴장일 달력: 게이트 재진입 금지 — 청산 11-20 · 신호 11-27 은 4/5 거래일이라 거절 (gate.judge, 11-28 실행 DIS 재현)")
def _():
    import yaml
    import gate as G
    rules = yaml.safe_load(Path("firm/gate_rules.yaml").read_text(encoding="utf-8"))
    idx = pd.bdate_range("2026-09-01", "2026-11-25")
    idx = idx[idx != pd.Timestamp("2026-11-26")]
    df = pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0, "Volume": 5e6}, index=idx)
    book = G.load_book().iloc[0:0]
    book = pd.concat([book, pd.DataFrame([{c: None for c in G.BOOK_COLS} | {
        "id": "2026-11-13-DIS", "ticker": "DIS", "status": "closed", "entry_date": "2026-11-14",
        "exit_date": "2026-11-20", "exit_reason": "손절", "risk_usd": 0}])], ignore_index=True).astype(object)
    ks = {"halted": False, "reasons": [], "equity": 100000}
    m = {"sector": "Communication Services", "earnings": None}
    fails, _, _ = G.judge("DIS", "2026-11-27", df, m, book, rules, 10, ks, [], None)
    assert any(f.startswith("재진입 금지 기간 (4/5") for f in fails), fails
    fails, _, _ = G.judge("DIS", "2026-11-30", df, m, book, rules, 10, ks, [], None)   # 5거래일 지난 뒤엔 풀림
    assert not any(f.startswith("재진입 금지") for f in fails), fails
    # 실적 차단 기간 끝 = 신호일 + (보유 10 + 1) 거래일: 신호 11-20 → 12-08 (예전 방식은 12-07 에서 끊겨 12-08 실적을 놓침)
    fails, _, _ = G.judge("DIS", "2026-11-20", df, m | {"earnings": pd.Timestamp("2026-12-08")}, book.iloc[0:0], rules, 10, ks, [], None)
    assert any("보유 기간 중 실적 발표 (12-08)" in f for f in fails), fails


@case("가상 장부 경계 입력 시험 묶음 (tests/ledger_edge_test.py — 빈 장부·휴장일·수량 0·음수 가격·결측 시세·장부 산술, 가짜 시세, 인터넷·AI 없음)")
def _():
    p = subprocess.run([sys.executable, str(REPO / "tests/ledger_edge_test.py")], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout[-800:] + p.stderr[-800:]


@case("R-020-1 표본 충분성 표 시험 묶음 (tests/research_sufficiency_test.py — 손 계산 값 대조, 인터넷·AI 없음)")
def _():
    p = subprocess.run([sys.executable, str(REPO / "tests/research_sufficiency_test.py")], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout[-800:] + p.stderr[-800:]


@case("R-021-1 점수 순서 비교 시험 묶음 (tests/research_score_order_test.py — 가짜 장부, 인터넷·AI 없음)")
def _():
    p = subprocess.run([sys.executable, str(REPO / "tests/research_score_order_test.py")], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout[-800:] + p.stderr[-800:]


@case("실행 기록 저장소 이름: 엔진에서 돌면 부서도 '<부서>-engine' 을 봄, 청구 분 추정용 api_repo 는 그대로 (home_repo.runs_repo)")
def _():
    import home_repo as H
    old = os.environ.get("GITHUB_REPOSITORY")
    try:
        os.environ["GITHUB_REPOSITORY"] = "o/ai-securities-engine"
        assert [H.runs_repo(r) for r in ("ai-securities", "chart-ai", "chart-ai-engine")] == ["ai-securities-engine", "chart-ai-engine", "chart-ai-engine"]
        assert H.api_repo("chart-ai") == "chart-ai"
        os.environ["GITHUB_REPOSITORY"] = "o/ai-securities"
        assert [H.runs_repo(r) for r in ("ai-securities", "chart-ai")] == ["ai-securities", "chart-ai"]
        os.environ.pop("GITHUB_REPOSITORY")
        assert H.runs_repo("swing-lab") == "swing-lab"
    finally:
        if old is None:
            os.environ.pop("GITHUB_REPOSITORY", None)
        else:
            os.environ["GITHUB_REPOSITORY"] = old


ok = all(r[1] for r in results)
for name, good, msg in results:
    print(("✅ " if good else "❌ ") + name + (f" — {msg}" if msg else ""))
shutil.rmtree(WORK, ignore_errors=True)
sys.exit(0 if ok else 1)
