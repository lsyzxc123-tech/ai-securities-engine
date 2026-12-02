"""과거 재현 오프라인 시험 — 네트워크·API 없이 핵심 규칙을 확인한다.

사용법: python3 tests/replay_test.py   (임시 폴더에서 돌아 실제 파일은 바뀌지 않음, 실패하면 종료 코드 1)
"""
import json
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
WORK = Path(tempfile.mkdtemp(prefix="replay-test-"))
for sub in ("firm", "agents"):
    shutil.copytree(REPO / sub, WORK / sub)
os.chdir(WORK)
sys.path.insert(0, str(REPO / "scripts"))
sys.dont_write_bytecode = True

import analysts as A  # noqa: E402
import features as F  # noqa: E402
from replay import check, decide, edgar, news, snapshot  # noqa: E402
from replay import score as RS  # noqa: E402
from replay import common as C  # noqa: E402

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


@case("학습 마감: 7/1 통과, 6/30 거부, 모르는 모델 거부")
def _():
    info = check.check_cutoff("claude-haiku-5-5", pd.Timestamp("2026-07-01"), Path("firm/model_cutoffs.yaml"))
    assert info["first_allowed_day"] == "2026-07-01" and info["margin_days"] == 0
    for model, start in (("claude-haiku-5-5", "2026-06-30"), ("없는-모델", "2026-07-01")):
        try:
            check.check_cutoff(model, pd.Timestamp(start), Path("firm/model_cutoffs.yaml"))
            raise AssertionError("통과하면 안 됨")
        except check.CheckFailed:
            pass


@case("1회 잠금: 겹치는 구간·준비 완료 후 재실행 거부")
def _():
    C.REGISTRY.parent.mkdir(exist_ok=True)
    check.REGISTRY = C.REGISTRY
    C.write_json(C.REGISTRY, {"used": [{"id": "x", "start": "2026-10-01", "end": "2026-12-01", "status": "scored",
                                         "code_hash": ""}]})
    try:
        check.lock({}, {})
        raise AssertionError("겹치는 구간 통과")
    except check.CheckFailed:
        pass
    C.write_json(C.REGISTRY, {"used": []})
    e = check.lock({}, {})
    assert e["status"] == "locked"
    assert check.lock({}, {})["status"] == "locked"          # 제출 전·같은 코드 → 이어서 허용
    check.set_status("submitted")
    try:
        check.lock({}, {})
        raise AssertionError("제출 후 재준비 통과")
    except check.CheckFailed:
        pass
    C.REGISTRY.unlink()


@case("요청 내용 = 실전 run_agent 가 만드는 것 / 답변 해석 = 실전과 동일")
def _():
    agent = {"id": "value-v1", "file": "agents/value-v1.md", "status": "incumbent"}
    ev, ai = {"picks_per_agent": 5}, {"analyst_model": "claude-haiku-5-5", "max_tokens": 3000, "daily_call_cap": 20}
    seen = {}

    def fake(model, system, user, max_tokens, job, cap):
        seen.update(model=model, system=system, user=user, max_tokens=max_tokens)
        return '{"picks": [{"ticker": "AAPL", "score": 150, "reason": "r"}, {"ticker": "ZZZ", "score": 5}]}'
    A.call = fake
    live = A.run_agent(agent, "2026-07-01", "T", "N", {"AAPL", "MSFT"}, ev, ai)
    b = decide.capture_request(agent, "2026-07-01", "T", "N", {"AAPL", "MSFT"}, ev, ai)
    assert b == seen, "요청 내용이 실전과 다름"
    got = decide.parse_with_live(agent, "2026-07-01", fake(*[None] * 6), {"AAPL", "MSFT"}, ev, ai)
    assert got == live == [{"ticker": "AAPL", "score": 100.0, "reason": "r"}]


@case("데스크 통합 = 실전 analysts.main() 결과와 동일")
def _():
    d = Path("desk/features")
    d.mkdir(parents=True, exist_ok=True)
    tick = ["AAPL", "MSFT", "NVDA", "AMZN", "META", "TSLA", "AMD", "NFLX", "COST", "JPM"]
    pd.DataFrame({"ticker": tick, "close": range(10)}).to_csv(d / "2026-07-01.csv", index=False)
    rng = np.random.default_rng(1)
    answers = {}

    def fake(model, system, user, max_tokens, job, cap):
        picks = [{"ticker": t, "score": float(rng.integers(0, 100)), "reason": "x"}
                 for t in rng.choice(tick, 5, replace=False)]
        answers[job] = {"picks": picks}
        return json.dumps(answers[job])
    A.call = fake
    A.main()
    live = pd.read_csv("desk/candidates/2026-07-01-analyst-desk.csv")
    res = pd.read_csv("desk/agents/2026-07-01.csv")
    reg = json.loads(Path("agents/registry.json").read_text(encoding="utf-8"))
    n_inc = sum(a["status"] == "incumbent" for a in reg["agents"])
    mine = decide.desk_consensus(res, n_inc, 8)
    assert list(mine.index) == list(live["ticker"]) and np.allclose(mine.values, live["score"].values)


@case("가격 지표 = 실전 features.main() 계산과 동일 (같은 일봉)")
def _():
    idx = pd.bdate_range("2025-06-02", "2026-07-01")
    rng = np.random.default_rng(3)
    tk = ["AAA", "BBB", F.BENCH]
    close = pd.DataFrame({t: 100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx)))) for t in tk}, index=idx)
    high, low = close * 1.01, close * 0.99
    vol = pd.DataFrame({t: rng.integers(1e5, 1e6, len(idx)).astype(float) for t in tk}, index=idx)
    px = pd.concat({"Close": close, "High": high, "Low": low, "Volume": vol}, axis=1)
    F.yf = types.SimpleNamespace(download=lambda *a, **k: px)
    F.load_universe = lambda: ["AAA", "BBB"]
    F.extras = lambda t: ({"pe": None, "fwd_pe": None, "pb": None, "sector": None, **dict.fromkeys(F.STMT_COLS)}, [])
    F.main()
    live = pd.read_csv("desk/features/2026-07-01.csv").set_index("ticker")
    d = idx[-1]
    for t in ("AAA", "BBB"):
        c = snapshot.one_year(close[t], d)
        # 실전은 period='1y' 를 yfinance 가 자른 결과 — 같은 일봉이 들어오면 같은 값이어야 함
        row = snapshot.price_row(t, close[t], high[t], low[t], vol[t], close[F.BENCH])
        for k, v in row.items():
            if k != "ticker" and v is not None:
                assert abs(round(v, 2) - live.loc[t, k]) < 1e-9, f"{t} {k}: {v} vs {live.loc[t, k]}"
        assert c.index.max() == d


@case("분할 되돌리기: d 이후 분할만 반영")
def _():
    s = pd.Series([10.0, 2.0], index=pd.to_datetime(["2026-08-03", "2026-05-01"]))
    assert snapshot.split_factor_after(s, pd.Timestamp("2026-07-01")) == 10.0
    assert snapshot.split_factor_after(s, pd.Timestamp("2026-09-01")) == 1.0


def fact(tag, start, end, val, filed, unit="USD", form="10-Q"):
    return {"tag": tag, "unit": unit, "start": pd.Timestamp(start) if start else pd.NaT, "end": pd.Timestamp(end),
            "val": val, "filed": pd.Timestamp(filed), "form": form}


@case("공시: 누계 빼기로 분기 값 · 제출일 이후 값은 안 보임 · 정정 반영")
def _():
    rows = [fact("NetCashProvidedByUsedInOperatingActivities", "2025-01-01", "2025-03-31", 10, "2025-05-01"),
            fact("NetCashProvidedByUsedInOperatingActivities", "2025-01-01", "2025-06-30", 25, "2025-08-01"),
            fact("NetCashProvidedByUsedInOperatingActivities", "2025-01-01", "2025-09-30", 45, "2025-11-01"),
            fact("NetCashProvidedByUsedInOperatingActivities", "2025-01-01", "2025-12-31", 70, "2026-02-01", form="10-K"),
            fact("Revenues", "2025-10-01", "2025-12-31", 100, "2026-02-01"),
            fact("Revenues", "2025-10-01", "2025-12-31", 120, "2026-03-15", form="10-Q/A")]
    facts = pd.DataFrame(rows)
    s = edgar.series(facts, "ocf", pd.Timestamp("2026-02-01"))
    assert list(s.values) == [25.0, 20.0, 15.0, 10.0], s
    s2 = edgar.series(facts, "ocf", pd.Timestamp("2025-10-31"))
    assert list(s2.values) == [15.0, 10.0], "제출 전 값이 보임 (누출)"
    assert edgar.series(facts, "rev", pd.Timestamp("2026-03-01")).iloc[0] == 100.0
    assert edgar.series(facts, "rev", pd.Timestamp("2026-03-15")).iloc[0] == 120.0
    assert edgar.series(facts, "rev", pd.Timestamp("2026-01-31")) is None


@case("공시: YoY 계산은 실전 features 함수 그대로")
def _():
    rows = []
    ends = pd.date_range("2025-03-31", periods=5, freq="QE")
    for i, e in enumerate(ends):
        s = (e - pd.offsets.QuarterBegin(startingMonth=1)).normalize()
        s = pd.Timestamp(e.year, e.month - 2, 1)
        rows.append(fact("Revenues", s, e, 100 + 10 * i, e + pd.Timedelta(days=30)))
        rows.append(fact("EarningsPerShareDiluted", s, e, 1 + 0.1 * i, e + pd.Timedelta(days=30), unit="USD/shares"))
    st = edgar.statements_asof(pd.DataFrame(rows), pd.Timestamp("2026-06-30"))
    assert abs(st["rev_yoy"] - (140 / 100 - 1) * 100) < 1e-9 and st["last_report"] == "2026-03-31"
    assert abs(st["_eps_ttm"] - (1.1 + 1.2 + 1.3 + 1.4)) < 1e-9


@case("뉴스: 기준 시각 이후 기사는 안 보임, 최신 3개·120자")
def _():
    df = pd.DataFrame({"created_at": pd.to_datetime(["2026-07-01T23:29:00Z", "2026-07-01T23:31:00Z",
                                                     "2026-07-01T10:00:00Z", "2026-06-30T10:00:00Z",
                                                     "2026-06-29T10:00:00Z"], utc=True),
                       "headline": ["a" * 200, "미래", "b", "c", "d"]})
    got = news.asof(df, C.cutoff_ts(pd.Timestamp("2026-07-01")))
    assert got == ["a" * 120, "b", "c"]


@case("블록 부트스트랩 고정 씨앗·판정 경계")
def _():
    x = np.random.default_rng(0).normal(0.5, 1, 89)
    assert RS.block_bootstrap(x) == RS.block_bootstrap(x)
    lo, hi = RS.block_bootstrap(x)
    assert lo < x.mean() < hi
    assert RS.verdict(59, 99, 1, 2) == "표본 부족"
    assert RS.verdict(60, 95, 0.01, 2) == "무작위보다 낫다는 근거 있음"
    assert RS.verdict(60, 94.9, 0.01, 2) == "근거 부족"
    assert RS.verdict(60, 96, 0.0, 2) == "근거 부족"
    assert RS.verdict(60, 5, -2, -0.1) == "무작위보다 못하다는 근거 있음"


@case("가상 장부: 오르기만 하면 낙폭 0, 수익 양수")
def _():
    idx = pd.bdate_range("2026-07-01", periods=40)
    up = pd.Series(np.linspace(100, 140, 40), index=idx)
    closes = pd.DataFrame({"AAA": up, "SPY": up}); opens = closes.copy()
    desk = pd.DataFrame({"date": idx[:20], "ticker": "AAA"})
    b = RS.book_mdd(desk, opens, closes, 10)
    assert b["book_mdd"] == 0 and b["book_ret"] > 0 and b["spy_mdd"] == 0


@case("비용 계산: Haiku 5.5 배치 가격")
def _():
    assert abs(decide.cost("claude-haiku-5-5", 1_000_000, 1_000_000) - 0.30) < 1e-12


@case("끝까지 흐름: 제출 → 실패 1건 재제출 → 봉인 → 채점·보고서 (가짜 API·가짜 주가)")
def _():
    import random_baseline  # noqa: F401
    tick = ["AAPL", "MSFT", "NVDA", "AMZN", "META", "TSLA", "AMD", "NFLX", "COST", "JPM", "V", "MA"]
    days = pd.bdate_range("2026-07-01", periods=70)
    C.SNAP.mkdir(parents=True, exist_ok=True)
    for d in days:
        pd.DataFrame({"ticker": tick, "close": 1.0}).to_csv(C.SNAP / f"{d.date()}.csv", index=False)
        (C.SNAP / f"{d.date()}-news.json").write_text("{}", encoding="utf-8")
    C.write_json(C.REGISTRY, {"used": [{"id": C.REPLAY_ID, "start": "2026-07-01", "end": "2026-11-04",
                                         "status": "locked", "code_hash": "", "criteria_doc": {"commit": "abcdef12"}}]})
    rng = np.random.default_rng(5)
    state = {"n": 0, "batches": {}}

    class Usage: input_tokens, output_tokens = 9500, 1200

    def msg(text, stop="end_turn"):
        return types.SimpleNamespace(model="claude-haiku-5-5", stop_reason=stop, usage=Usage(),
                                     content=[types.SimpleNamespace(type="text", text=text)])

    class Batches:
        def create(self, requests):
            bid = f"b{len(state['batches'])}"
            state["batches"][bid] = requests
            return types.SimpleNamespace(id=bid)

        def retrieve(self, bid):
            return types.SimpleNamespace(processing_status="ended", request_counts={})

        def results(self, bid):
            for i, r in enumerate(state["batches"][bid]):
                if bid == "b0" and i == 0:      # 첫 배치 첫 건은 잘림 → 재제출 대상
                    m = msg('{"picks": [', "max_tokens")
                else:
                    picks = [{"ticker": t, "score": float(rng.integers(0, 100)), "reason": "x"}
                             for t in rng.choice(tick, 5, replace=False)]
                    m = msg(json.dumps({"picks": picks}))
                yield types.SimpleNamespace(custom_id=r["custom_id"], result=types.SimpleNamespace(type="succeeded", message=m))

    class Messages:
        batches = Batches()

        def create(self, **k):
            return msg("ok")

        def count_tokens(self, **k):
            return types.SimpleNamespace(input_tokens=9500)

    decide.client = lambda: types.SimpleNamespace(messages=Messages())
    decide.tg = RS.tg = lambda t: None
    C.REGISTRY.unlink()                             # 잠금 전 상태에서 시작
    decide.ready()                                  # 제출 준비는 잠금·배치 없이
    assert check.status() is None and not state["batches"], "준비 단계에서 잠금·제출되면 안 됨"
    try:
        decide.submit()
        raise AssertionError("잠금 전 제출 통과")
    except Exception:
        pass
    sys.path.insert(0, str(REPO / "scripts" / "replay"))
    import run as R
    sys.argv = ["run.py", "lock"]
    try:
        R.main()
        raise AssertionError("조건 통과 기록 없이 잠금됨")
    except RuntimeError as e:
        assert "조건" in str(e)
    assert check.status() is None
    (C.SNAP / "_conditions_ok.json").write_text("{}", encoding="utf-8")
    check.check_criteria_doc = lambda: {"commit": "abcdef12", "committed_at": "", "sha256": ""}
    R.main()                                        # 조건·준비 통과 → 잠금
    assert check.status() == "locked"
    sys.argv = ["run.py", "submit"]
    R.main()
    assert check.status() == "submitted" and len(state["batches"]["b0"]) == 70 * 4
    decide.collect()
    assert "b1" in state["batches"] and len(state["batches"]["b1"]) == 1, "재제출 1건이어야 함"
    decide.collect()
    st = C.read_json(C.STATE, {})
    assert check.status() == "decided" and not st["invalid_days"], st.get("invalid_days")
    assert len(list((C.OUT / "candidates").glob("*.csv"))) == 70
    assert 0 < st["cost_usd"] < 1.0

    idx = pd.bdate_range("2026-06-20", "2026-12-31")
    cl = pd.DataFrame({t: 100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx)))) for t in tick + ["SPY"]}, index=idx)
    RS.S.download = lambda tickers, start: (cl * 0.999, cl)
    RS.main()
    sm = C.read_json(C.OUT / "summary.json", {})
    assert sm["main_10"]["verdict"] in ("근거 부족", "무작위보다 낫다는 근거 있음", "무작위보다 못하다는 근거 있음")
    assert check.status() == "scored" and C.REPORT.exists()
    assert len(sm["agents_10"]) == 4 and sm["by_count_10"] and sm["book"]
    RS.main()                                    # 두 번째 10일 채점은 거부(1회만)
    assert C.read_json(C.OUT / "summary.json", {})["scored_at"] == sm["scored_at"]
    first = (C.OUT / "agents" / f"{days[0].date()}.csv")
    first.write_text("변조", encoding="utf-8")
    try:
        RS.main(h20=True)
        raise AssertionError("봉인 변조를 못 잡음")
    except RuntimeError as e:
        assert "봉인" in str(e)
    print(C.REPORT.read_text(encoding="utf-8")[:600])


def fake_px(tickers, idx, missing=()):
    rng = np.random.default_rng(7)
    data = {}
    for f in ("Open", "High", "Low", "Close", "Adj Close", "Volume"):
        for t in tickers:
            data[(f, t)] = np.nan if t in missing else 100 + rng.random(len(idx))
    return pd.DataFrame(data, index=idx)


@case("조건 1: 빠진 종목은 다시 받고, 끝내 없으면 중단")
def _():
    idx = pd.bdate_range("2025-06-01", "2026-11-04")
    calls = []

    def dl(tickers, **k):
        calls.append(list(tickers))
        if len(calls) == 1:
            return fake_px(tickers, idx, missing={"AMD"})
        return fake_px(tickers, idx)
    snapshot.yf = types.SimpleNamespace(download=dl)
    snapshot.time = types.SimpleNamespace(sleep=lambda s: None)
    P = snapshot.download_prices(["AAPL", "AMD"])
    assert calls[1] == ["AMD"] and P["close"]["AMD"].notna().all()
    snapshot.yf = types.SimpleNamespace(download=lambda tickers, **k: fake_px(tickers, idx, missing={"AMD"}))
    try:
        snapshot.download_prices(["AAPL", "AMD"])
        raise AssertionError("빠진 종목인데 통과")
    except snapshot.ConditionError as e:
        assert "AMD" in str(e)


@case("조건 3·4: 실전 비교(가격 차이 0, 거래량 따로) · 종목별 빈칸 표")
def _():
    lf = Path("desk/features")
    lf.mkdir(parents=True, exist_ok=True)
    C.SNAP.mkdir(parents=True, exist_ok=True)
    snapshot.SNAP = C.SNAP
    cols = ["ticker"] + snapshot.PRICE_COLS + ["rvol"] + snapshot.BLANK_COLS
    base = pd.DataFrame([{c: (t if c == "ticker" else 1.23) for c in cols} for t in ("AAA", "XOM")])
    for d in snapshot.LIVE_DAYS:
        base.to_csv(lf / f"{d}.csv", index=False)
        rep = base.copy()
        rep.loc[1, "rvol"] = 1.30                       # 거래량 차이는 중단 사유 아님
        rep.loc[1, "rev_yoy"] = np.nan                  # 빈칸도 중단 사유 아님
        rep.to_csv(C.SNAP / f"{d}.csv", index=False)
    m = snapshot.live_match()
    price = m[m["kind"] == "price"]
    assert (price["n_diff"] == 0).all() and (price["n_missing"] == 0).all()
    assert int(m[(m["column"] == "rvol")]["n_diff"].iloc[0]) == 1
    b = snapshot.blank_report(snapshot.LIVE_DAYS).set_index("ticker")
    assert b.loc["XOM", "rev_yoy"] == 2 and b.loc["AAA", "rev_yoy"] == 0
    rep = base.copy()
    rep.loc[0, "ret_20"] = 1.24
    rep.to_csv(C.SNAP / "2026-11-04.csv", index=False)
    m = snapshot.live_match()
    bad = m[(m["kind"] == "price") & (m["n_diff"] > 0)]
    assert list(bad["column"]) == ["ret_20"] and "AAA" in bad["diff_tickers"].iloc[0]


@case("주식 수: 보고서 표지 값 (주식 종류별 합산, 제출일 이후는 안 보임)")
def _():
    rows = []
    for i, e in enumerate(pd.to_datetime(["2025-04-25", "2025-07-25", "2025-10-24", "2026-01-23", "2026-04-24"])):
        for cls_val in (100.0, 50.0):
            rows.append({"tag": edgar.DEI_SHARES, "unit": "shares", "start": pd.NaT, "end": e, "val": cls_val - i,
                         "filed": e + pd.Timedelta(days=5), "form": "10-Q", "accn": f"a{i}"})
    f = pd.DataFrame(rows)
    t = edgar.dei_shares(f, pd.Timestamp("2026-06-30")).sort_values("end")
    assert len(t) == 5 and t["val"].iloc[-1] == 150 - 8 and t["val"].iloc[0] == 150
    assert len(edgar.dei_shares(f, pd.Timestamp("2025-12-31"))) == 3


@case("분할 보정: 분할 전 값은 비율을 곱함, 기준이 불확실하면 빈칸")
def _():
    sp = pd.Series([10.0], index=pd.to_datetime(["2025-11-17"]))
    asof = pd.Timestamp("2026-07-15")
    # 표지 주식 수: 분할 전 기준일 → ×10, 분할 후 → 그대로, 분할일 ±3일 → 빈칸
    dei = pd.DataFrame({"end": pd.to_datetime(["2025-07-15", "2025-11-15", "2026-01-20"]),
                        "val": [430.0, 425.0, 4200.0], "filed": pd.to_datetime(["2025-07-20", "2025-11-20", "2026-01-25"])})
    a = edgar.split_adjust(dei, sp, asof, "dei")
    assert a.iloc[0] == 4300 and np.isnan(a.iloc[1]) and a.iloc[2] == 4200
    # 재무상태표: 분할 전 제출 → ×10, 분기 말 분할 후 → 그대로, 분기 말 분할 전·제출 분할 후 → 빈칸
    gp = pd.DataFrame({"end": pd.to_datetime(["2025-06-30", "2025-09-30", "2025-12-31"]),
                       "val": [430.0, 428.0, 4250.0], "filed": pd.to_datetime(["2025-07-20", "2026-01-25", "2026-01-25"])})
    b = edgar.split_adjust(gp, sp, asof, "gaap")
    assert b.iloc[0] == 4300 and np.isnan(b.iloc[1]) and b.iloc[2] == 4250
    # asof 보다 뒤의 분할은 반영 안 함 (미래 정보)
    c = edgar.split_adjust(dei, sp, pd.Timestamp("2025-11-01"), "dei")
    assert c.iloc[0] == 430


@case("분할 보정 → share_chg_yoy 정상, 불확실하면 share_chg_yoy·pb 빈칸")
def _():
    ends = pd.to_datetime(["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31"])
    rows = []
    for i, e in enumerate(ends):
        sh = 430.0 if e < pd.Timestamp("2025-11-17") else 4250.0
        rows.append({"tag": "CommonStockSharesOutstanding", "unit": "shares", "start": pd.NaT, "end": e, "val": sh,
                     "filed": e + pd.Timedelta(days=25), "form": "10-Q", "accn": f"g{i}"})
        rows.append({"tag": "StockholdersEquity", "unit": "USD", "start": pd.NaT, "end": e, "val": 1000.0,
                     "filed": e + pd.Timedelta(days=25), "form": "10-Q", "accn": f"g{i}"})
    f = pd.DataFrame(rows)
    sp = pd.Series([10.0], index=pd.to_datetime(["2025-11-17"]))
    st = edgar.statements_asof(f, pd.Timestamp("2026-07-01"), sp)
    assert abs(st["share_chg_yoy"] - (4250 / 4300 - 1) * 100) < 1e-9, st["share_chg_yoy"]
    no = edgar.statements_asof(f, pd.Timestamp("2026-07-01"), None)       # 보정 없으면 +888% (틀린 값)
    assert no["share_chg_yoy"] > 800
    f.loc[(f["end"] == ends[0]), "filed"] = pd.Timestamp("2025-12-01")       # 분기 말 분할 전·제출 분할 후 → 불확실
    st2 = edgar.statements_asof(f, pd.Timestamp("2026-07-01"), sp)
    assert st2["share_chg_yoy"] is None
    f.loc[(f["end"] == ends[-1]) & (f["tag"] == "CommonStockSharesOutstanding"), "filed"] = pd.Timestamp("2026-04-25")
    f.loc[(f["end"] == ends[-1]) & (f["tag"] == "CommonStockSharesOutstanding"), "end"] = ends[-1]


@case("52·53주 회계연도: 12·16주 분기도 분기로 인식 (COST·PEP 형태)")
def _():
    # 회계연도 시작 2025-09-01, 12·12·12·16주 분기, 10-Q 는 누계, 10-K 는 연간
    fy0 = pd.Timestamp("2024-09-02")
    rows = []
    for fy in range(2):
        st = fy0 + pd.Timedelta(weeks=52 * fy)
        cum = 0
        for k, w in enumerate((12, 24, 36, 52)):
            end = st + pd.Timedelta(weeks=w) - pd.Timedelta(days=1)
            cum = 100 * (fy + 1) * w / 12
            rows.append(fact("Revenues", st, end, cum, end + pd.Timedelta(days=30), form="10-K" if w == 52 else "10-Q"))
    f = pd.DataFrame(rows)
    s = edgar.series(f, "rev", pd.Timestamp("2026-12-31"))
    assert s is not None and len(s) == 8, s
    assert abs(s.iloc[0] - (200 * 52 / 12 - 200 * 36 / 12)) < 1e-6        # 16주 4분기 = 연간 − 36주 누계
    st = edgar.statements_asof(f, pd.Timestamp("2026-12-31"))
    assert st["rev_yoy"] is not None and abs(st["rev_yoy"] - 100) < 1e-9


@case("조건 5: share_chg_yoy 실전 대비 100%p 넘는 차이 검출")
def _():
    lf = Path("desk/features")
    snapshot.SNAP = C.SNAP
    for d in snapshot.LIVE_DAYS:
        a = pd.DataFrame({"ticker": ["NFLX", "AAPL"], "share_chg_yoy": [-1.0, -2.0]})
        b = pd.DataFrame({"ticker": ["NFLX", "AAPL"], "share_chg_yoy": [880.0, np.nan]})
        a.to_csv(lf / f"{d}.csv", index=False)
        b.to_csv(C.SNAP / f"{d}.csv", index=False)
    g = snapshot.share_gap()
    assert list(g["ticker"]) == ["NFLX", "NFLX"]      # 빈칸(AAPL)은 차이로 안 셈


shutil.rmtree(WORK, ignore_errors=True)
ok = sum(r[1] for r in results)
for name, passed, err in results:
    print(("✅ " if passed else "❌ ") + name + (f" — {err}" if err else ""))
print(f"{ok}/{len(results)} 통과")
sys.exit(0 if ok == len(results) else 1)
