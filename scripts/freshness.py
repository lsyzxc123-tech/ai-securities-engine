"""시세 신선도 검사 — 받아야 할 거래일 봉이 아직 없으면 그날 게이트 판정·장부 기록을 하지 않는다 (2026-11-29, 수리 PR ④).

왜: 11-26·11-28(KST) 실행에서 야후가 그날 봉을 값 없이 줬다. 게이트는 그것을 모른 채 하루 전 시세로 판정했다
    docs/분석/11-27봉누락_원인·영향_2026-11-28.md 7-2절.

판단 (gate.main 이 시세를 받은 직후 부름)
  - 기대 거래일 = 지금(미국 동부) 이미 확정돼 있어야 할 마지막 거래일 (scripts/market_calendar.py, 휴장일·반일장 반영)
  - SPY 마지막 '값 있는' 봉 < 기대 거래일 (SPY 를 아예 못 받으면 예전대로 gate 가 실패로 끝냄)  → '시세 없음': 판정·진입·청산·자산 줄 모두 안 함. 장부 파일은 그대로 둔다
  - 신호일 < SPY 마지막 봉 (다음 거래일 봉이 이미 나옴) → '판정 늦음 — 건너뜀': 그 신호일 티켓만 판정하지 않음
    (이미 지나간 시가로 진입시키면 결과를 보고 고르는 셈이라서). 장부 갱신·자산 줄은 정상
  - 빈 봉을 전날 값으로 채워 쓰지 않는다
기록: 문제가 있을 때만 ledger/data_status.csv 에 한 줄 + 실행 요약 + ::warning:: (텔레그램 아침 요약이 이 줄을 읽음).
      종목별 '마지막 봉 날짜 / 빠진 거래일 수' 표는 매번 로그에 찍는다 (원인을 추정이 아니라 사실로 남기려고).
"""
import html
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

import market_calendar as MC

STATUS = Path("ledger/data_status.csv")
COLS = ["run_utc", "run_et", "expected_session", "spy_last", "signal_date", "status", "missing_sessions", "stale_tickers", "note"]
BENCH = "SPY"


def future_cutoff(now_et: datetime | None = None, cal: dict | None = None) -> pd.Timestamp:
    """이 시각에 확정돼 있어야 할 마지막 거래일 (이보다 뒤 날짜 봉은 아직 미완성)."""
    return pd.Timestamp(MC.expected_session(now_et, cal))


def drop_future(px: dict, now_et: datetime | None = None, cal: dict | None = None) -> tuple[dict, list[str]]:
    """기대 거래일보다 뒤 날짜 봉을 버린다 (2026-11-30 사용자 승인, 23시간 거래 대비). 반환: (시세, 봉을 뺀 종목).

    왜: 12-06(일) 21:00 ET 부터 야간 세션 21:00~24:00 체결은 '다음 거래일' 로 잡힌다. 실행이 ET 21:00(KST 11:00) 뒤면
    야후가 다음 거래일의 미완성 봉(야간 몇 시간 치)을 줄 수 있다 → 야간 첫 체결가로 진입, 얇은 야간 가격으로 손절,
    '판정 늦음' 오발동 (docs/분석/23시간거래_시세점검_2026-11-30.md). 그 봉은 다음 실행이 확정 값으로 처리한다.
    실행이 ET 16:30~21:00 인 보통 날은 뒤 날짜 봉이 없어 결과가 그대로다.
    """
    cut_at = future_cutoff(now_et, cal)
    out, cut = {}, []
    for t, df in px.items():
        if df is not None and len(df) and df.index[-1] > cut_at:
            df = df[df.index <= cut_at]
            cut.append(t)
        if df is not None and not df.empty:
            out[t] = df
    return out, cut


def last_bars(px: dict) -> dict[str, str]:
    """종목별 마지막 '값 있는' 봉 날짜 (gate.download 가 빈 줄은 이미 뺐음)."""
    return {t: df.index[-1].strftime("%Y-%m-%d") for t, df in px.items() if df is not None and len(df)}


def check(px: dict, signal: str | None, has_new: bool, now_et: datetime | None = None, cal: dict | None = None) -> dict:
    now_et = (now_et or datetime.now(MC.ET)).astimezone(MC.ET)
    exp = MC.expected_session(now_et, cal).strftime("%Y-%m-%d")
    bars = last_bars(px)
    spy = bars.get(BENCH)
    stale = sorted(t for t, d in bars.items() if d < exp)
    miss = MC.count(spy, exp, cal) if spy else None
    out = {"run_et": now_et.strftime("%Y-%m-%d %H:%M"), "expected_session": exp, "spy_last": spy,
           "signal_date": signal, "missing_sessions": miss, "stale_tickers": stale, "bars": bars}
    if spy is not None and spy < exp:
        out |= {"status": "시세 없음", "note": f"{BENCH} 마지막 값 있는 봉 {spy} < 기대 거래일 {exp} — 판정·장부 기록 안 함"}
    elif has_new and signal and signal < spy:
        out |= {"status": "판정 늦음", "note": f"신호일 {signal} 다음 거래일 봉({spy})이 이미 있음 — 이 신호일 티켓은 건너뜀"}
    else:
        out |= {"status": "ok", "note": ""}
    return out


def print_table(res: dict) -> None:
    bars, exp = res["bars"], res["expected_session"]
    print(f"  시세 신선도: 기대 거래일 {exp} (미국 동부 {res['run_et']}) · {BENCH} 마지막 봉 {res['spy_last']} → {res['status']}")
    for t in sorted(bars):
        n = MC.count(bars[t], exp)
        print(f"    {t:<6} 마지막 봉 {bars[t]} · 빠진 거래일 {max(n, 0)}")


def record(res: dict, path: Path = STATUS) -> None:
    """문제가 있을 때만 부름. ledger/data_status.csv 한 줄 + 실행 요약 + 경고."""
    row = {"run_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **{k: res.get(k) for k in COLS if k != "run_utc"}}
    row["stale_tickers"] = " ".join(res.get("stale_tickers") or [])
    old = pd.read_csv(path) if path.exists() and path.stat().st_size > 0 else pd.DataFrame(columns=COLS)
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.concat([old, pd.DataFrame([row], columns=COLS)], ignore_index=True).to_csv(path, index=False)
    msg = f"⚠️ {res['status']}: {res['note']}"
    print(f"::warning::{msg}")
    s = os.environ.get("GITHUB_STEP_SUMMARY")
    if s:
        with open(s, "a", encoding="utf-8") as f:
            f.write(f"\n{msg}\n")


def today_line(path: Path = STATUS, today_kst: str | None = None) -> str | None:
    """텔레그램 아침 요약용: 오늘(KST) 기록된 '시세 없음'·'판정 늦음' 이 있으면 한 줄."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    d = pd.read_csv(path)
    if d.empty:
        return None
    kst = pd.to_datetime(d["run_utc"], utc=True).dt.tz_convert("Asia/Seoul").dt.strftime("%Y-%m-%d")
    today_kst = today_kst or datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d")
    d = d[kst == today_kst]
    if d.empty:
        return None
    r = d.iloc[-1]
    return f"⚠️ <b>{html.escape(str(r['status']))}</b> — {html.escape(str(r['note']))}"
