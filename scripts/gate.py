"""리스크·컴플라이언스 게이트 (섀도 모드) — AI 없이 규칙 코드로만 판정한다.

매일 하는 일
1) 가상 장부 갱신 : 어제 통과한 티켓을 오늘 시가에 진입시키고, 열린 포지션은 손절·익절·보유기간 만료로 청산
2) 킬스위치 계산 : 가상 계좌의 하루·주간 손실, 고점 대비 낙폭
3) 오늘의 티켓   : 부서 후보를 현재 설정(firm/tunable.yaml)대로 합쳐 상위 종목을 고름
4) 판정         : 티켓마다 컴플라이언스 → 리스크 규칙을 검사. 하나라도 걸리면 거절 (이유 전부 기록)
5) 기록         : 통과한 티켓은 다음 거래일 시가 진입 대기로 장부에 넣고, 모든 판정은 감사 기록에 남김

규칙은 firm/gate_rules.yaml (사용자만 수정). 체결은 일봉으로 가정한다:
진입 = 신호 다음 거래일 시가, 같은 날 손절·익절이 모두 닿으면 손절로 처리(보수적).
수수료·슬리피지: 매수는 costs.slippage_bps 만큼 비싸게, 매도는 그만큼 싸게 체결한 것으로 기록 (costs.start_date 이후 체결만).
수량: 진입 전날까지의 가상 장부 평가액 기준 (고정 계좌 크기 아님).
현금·총노출 한도(선택): gate_rules 의 risk.max_gross_exposure_pct 가 있으면 매수 금액 합계를 현금 기준 한도 안으로 묶는다
(판정 단계·진입 단계 두 번). 없으면 예전과 똑같이 돈다. 값은 비공개 firm/gate_rules.yaml 에만 둔다.
"""
import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yaml

import engine_params as EP   # 비공개 평가 기준 숫자 (못 읽으면 실행을 멈춤)
import market_calendar as MC   # 휴장일·반일장 달력 (2026-11-29, firm/market_calendar.yaml)

RULES = Path("firm/gate_rules.yaml")
TUNABLE = Path("firm/tunable.yaml")
CAND = Path("desk/candidates")
TICKETS = Path("desk/tickets")
LOG = Path("ledger/gate_log.csv")
BOOK = Path("ledger/shadow_book.csv")
EQUITY = Path("ledger/shadow_equity.csv")
STATE = Path("ledger/gate_state.json")
BOOK_COLS = ["id", "ticker", "sector", "signal_date", "status", "entry_date", "entry", "stop", "target",
             "shares", "risk_usd", "exit_date", "exit", "exit_reason", "pnl_usd", "r_multiple", "depts", "last",
             "risk_scale"]
BENCH = "SPY"


# ---------- 데이터 ----------
def read_csv(p: Path) -> pd.DataFrame:
    return pd.read_csv(p) if p.exists() and p.stat().st_size > 0 else pd.DataFrame()


def load_book() -> pd.DataFrame:
    b = read_csv(BOOK)
    for c in BOOK_COLS:
        if c not in b:
            b[c] = None
    return b[BOOK_COLS].astype(object)


def _frames(px, tickers: list[str]) -> dict[str, pd.DataFrame]:
    out = {}
    for t in tickers:
        try:
            df = pd.DataFrame({f: px[f][t] for f in ["Open", "High", "Low", "Close", "Volume"]}).dropna()
        except KeyError:
            continue
        if not df.empty:
            out[t] = df
    return out


def download(tickers: list[str], auto_adjust: bool = True, retries: int = 2) -> dict[str, pd.DataFrame]:
    """일봉 받기. 묶음으로 받다가 빠진 종목은 한 종목씩 다시 받는다 (2026-11-10 추가, 사용자 승인).

    그래도 못 받은 종목은 결과에 없다 → main 이 직전 확정 종가로 평가하고 경고를 남긴다.
    auto_adjust=False 는 배당 조정을 하지 않은 실제 거래 가격 (원본 대조용, scripts/diag_reconcile.py).
    """
    import yfinance as yf
    tickers = sorted(set(tickers) | {BENCH})
    kw = dict(period="15mo", auto_adjust=auto_adjust, progress=False, group_by="column")  # 15개월 = 200일선 계산용
    px = yf.download(tickers, **kw)
    out = {} if px is None or px.empty else _frames(px, tickers)
    for _ in range(retries):
        lost = [t for t in tickers if t not in out]
        if not lost:
            break
        for t in lost:
            try:
                one = yf.download([t], **kw)
                if one is not None and not one.empty:
                    out.update(_frames(one, [t]))
            except Exception as ex:
                print(f"  시세 다시 받기 실패: {t} ({type(ex).__name__})")
    if not out:
        raise RuntimeError("가격 데이터를 받지 못함")
    return out


def px_missing(book: pd.DataFrame, px: dict) -> list[dict]:
    """보유 중인데 최신 거래일 시세가 없는 종목 (2026-11-10 추가). 평가는 직전 확정 종가로 하고 이 목록으로 경고한다."""
    if BENCH not in px:
        return []
    last_day = px[BENCH].index[-1]
    out = []
    for _, r in book[book["status"] == "open"].iterrows():
        df = px.get(r["ticker"])
        if df is not None and df.index[-1] >= last_day:
            continue
        if df is not None:
            out.append({"ticker": r["ticker"], "asof": df.index[-1].strftime("%Y-%m-%d"), "price": round(float(df["Close"].iloc[-1]), 4)})
        else:
            v = pd.to_numeric(r.get("last"), errors="coerce")
            out.append({"ticker": r["ticker"], "asof": None, "price": round(float(v if pd.notna(v) else r["entry"]), 4),
                        "basis": "장부의 직전 현재가" if pd.notna(v) else "매수가"})
    return out


SETTLE_ET = (16, 30)  # 미국 동부 16:30 = 장 마감(16:00) + 30분. 이 시각 전의 '오늘' 일봉은 확정 전으로 본다


def drop_unsettled(px: dict, now_et: datetime | None = None) -> tuple[dict, list[str]]:
    """확정 전인 오늘 일봉을 뺀다 (2026-11-10 추가, 사용자 승인). 반환: (시세, 오늘 봉을 뺀 종목).

    왜: 2026-11-05 장중(미국 09:39) 수동 실행 때 오늘 봉의 시가 칸에 든 전날 시가가 매수가로 기록됐다 (docs/장부_원본대조_2026-11-10.md).
    효과: 장중·장전에 돌려도 오늘 봉으로는 진입·청산·자산 기록을 하지 않는다. 장 마감 후 실행(예약 23:30 UTC)이 확정 값으로 처리한다.
    """
    now_et = now_et or datetime.now(ZoneInfo("America/New_York"))
    if (now_et.hour, now_et.minute) >= SETTLE_ET:
        return px, []
    today = pd.Timestamp(now_et.date())
    out, cut = {}, []
    for t, df in px.items():
        if len(df) and df.index[-1] >= today:
            df = df[df.index < today]
            cut.append(t)
        if not df.empty:
            out[t] = df
    return out, cut


def atr(df: pd.DataFrame, n: int = 14) -> float:
    c = df["Close"]
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - c.shift()).abs(), (df["Low"] - c.shift()).abs()], axis=1).max(axis=1)
    return float(tr.ewm(alpha=1 / n, adjust=False).mean().iloc[-1])


def meta(t: str) -> dict:
    """섹터와 다음 실적 발표일 (실패하면 None)."""
    import yfinance as yf
    out = {"sector": None, "earnings": None}
    tk = yf.Ticker(t)
    try:
        out["sector"] = (tk.info or {}).get("sector")
    except Exception:
        pass
    try:
        cal = tk.calendar
        dates = []
        if isinstance(cal, dict):
            v = cal.get("Earnings Date")
            dates = v if isinstance(v, list) else [v] if v else []
        elif cal is not None and hasattr(cal, "loc") and "Earnings Date" in getattr(cal, "index", []):
            dates = list(cal.loc["Earnings Date"].values)
        ds = sorted(pd.Timestamp(d).date() for d in dates if d is not None and not pd.isna(d))
        future = [d for d in ds if d >= date.today() - timedelta(days=1)]
        out["earnings"] = future[0] if future else None
    except Exception:
        pass
    return out


# ---------- 하락장 방어 (시장 국면) ----------
def regime(spy: pd.DataFrame | None, cfg: dict | None) -> dict:
    """SPY와 200일선의 거리로 시장 상태를 판단. scale = 위험 한도에 곱할 배수 (0이면 신규 진입 중단)."""
    if not cfg or not cfg.get("enabled"):
        return {"state": "off", "scale": 1.0, "dist": None, "label": "하락장 방어 꺼짐"}
    if spy is None or len(spy) < cfg["ma_days"]:
        return {"state": "unknown", "scale": 1.0, "dist": None, "label": "시장 국면 판단 불가 (데이터 부족)"}
    c = spy["Close"]
    dist = ((c / c.rolling(cfg["ma_days"]).mean()) - 1) * 100
    recent = dist.dropna().tail(int(cfg.get("confirm_days", 2)))
    d0 = round(float(dist.iloc[-1]), 2)
    blk = cfg.get("block_below_pct")
    if blk is not None and len(recent) == int(cfg.get("confirm_days", 2)) and (recent <= blk).all():
        return {"state": "block", "scale": 0.0, "dist": d0,
                "label": f"하락장: SPY 200일선 {d0:+.1f}% → 신규 진입 중단"}
    if len(recent) == int(cfg.get("confirm_days", 2)) and (recent < 0).all():
        sc = float(cfg.get("below_scale", 0.5))
        return {"state": "caution", "scale": sc, "dist": d0,
                "label": f"주의: SPY 200일선 {d0:+.1f}% → 위험 한도 {int(sc * 100)}%로 축소"}
    if d0 < 0:  # 아래로 내려갔지만 아직 연속 조건 미충족
        return {"state": "normal", "scale": 1.0, "dist": d0,
                "label": f"상승장 유지: SPY 200일선 {d0:+.1f}% (내려간 첫날, 내일도 아래면 '주의'로 전환)"}
    return {"state": "normal", "scale": 1.0, "dist": d0, "label": f"상승장: SPY 200일선 {d0:+.1f}%"}


# ---------- 실적 악재 거부권 ----------
def load_vetoes() -> pd.DataFrame:
    v = read_csv(Path("desk/vetoes/earnings-ai.csv"))
    if not v.empty:
        v["date"] = pd.to_datetime(v["date"])
    return v


def veto_for(vetoes: pd.DataFrame, ticker: str, day: str, cfg: dict | None) -> dict | None:
    """그날(day)까지 나온 earnings-ai 악재 판정 중 기간·점수 조건에 맞는 가장 최근 것 (미래 판정은 보지 않음)."""
    if not cfg or not cfg.get("enabled") or vetoes.empty:
        return None
    d = pd.Timestamp(day)
    hit = vetoes[(vetoes["ticker"] == ticker) & (vetoes["date"] <= d)
                 & (vetoes["date"] >= d - pd.Timedelta(days=int(cfg["lookback_days"])))
                 & (vetoes["score"] <= cfg["max_score"])]
    if hit.empty:
        return None
    r = hit.sort_values("date").iloc[-1]
    return {"score": float(r["score"]), "date": r["date"].strftime("%m-%d")}


# ---------- 티켓 ----------
def make_tickets(params: dict, rules: dict | None = None) -> tuple[str | None, pd.DataFrame]:
    """부서 후보를 합쳐 오늘의 티켓을 만든다.

    2026-11-05 수정: 예전에는 '전 부서 통틀어 가장 최근 날짜 하루'만 써서, 날짜가 하루 늦은 부서는
    통째로 빠졌다(실제로 earnings-ai 혼자 티켓을 뽑음). 이제는
      - 미래 신호일(미국 동부 기준 오늘보다 뒤)은 제외
      - 가중치 0인 부서(섀도)는 제외 — 기록은 남지만 티켓에는 반영 안 함
      - 부서마다 각자의 최신 신호일을 쓰고, 기준일(가장 최근 신호일)보다
        max_lag_bdays 거래일 넘게 늦은 부서는 오래된 것으로 보고 제외
    """
    files = [f for f in CAND.glob("*.csv") if f.stat().st_size > 0]
    if not files:
        return None, pd.DataFrame()
    c = pd.concat((pd.read_csv(f) for f in files), ignore_index=True)
    if c.empty:
        return None, pd.DataFrame()
    c["date"] = pd.to_datetime(c["date"]).dt.normalize()
    today_et = pd.Timestamp(datetime.now(ZoneInfo("America/New_York")).date())
    fut = c[c["date"] > today_et]
    if not fut.empty:
        print(f"  티켓: 미래 신호일 {len(fut)}건 제외 ({', '.join(sorted(fut['dept'].unique()))}, "
              f"기준 오늘 {today_et:%Y-%m-%d} ET)")
    c = c[c["date"] <= today_et].copy()
    c["w"] = c["dept"].map(lambda x: float(params.get(f"weight_{x}", 0.0)))
    shadow = sorted(c.loc[c["w"] <= 0, "dept"].unique())
    if shadow:
        print(f"  티켓: 섀도(가중치 0) 제외 — {', '.join(shadow)}")
    c = c[c["w"] > 0]
    if c.empty:
        return None, pd.DataFrame()
    last = c.groupby("dept")["date"].max()
    signal = last.max()
    max_lag = int(((rules or {}).get("tickets") or {}).get("max_lag_bdays", 1))
    use = {}
    for dept, dt in last.items():
        lag = MC.count(dt, signal)  # 기준일보다 몇 거래일 늦은지 (휴장일은 빼고 셈 — 2026-11-29 달력)
        ok = lag <= max_lag
        print(f"  티켓: {dept} 신호일 {dt:%Y-%m-%d} (기준보다 {lag}거래일 늦음) → {'사용' if ok else '오래됨, 제외'}")
        if ok:
            use[dept] = dt
    d = pd.concat([c[(c["dept"] == k) & (c["date"] == v)] for k, v in use.items()], ignore_index=True)
    d["norm"] = d.groupby("dept")["score"].rank(pct=True)  # 부서별 척도 통일
    d["contrib"] = d["norm"] * d["w"]
    g = d.groupby("ticker").agg(composite=("contrib", "sum"), depts=("dept", lambda x: ", ".join(sorted(set(x))))).reset_index()
    g = g[g["composite"] >= params["min_composite"]].sort_values("composite", ascending=False).head(int(params["top_n"]))
    return signal.strftime("%Y-%m-%d"), g


# ---------- 장부 ----------
def bdays_between(a: pd.Timestamp, idx: pd.DatetimeIndex) -> int:
    return int((idx > a).sum())


def slip_on(rules: dict, day) -> float:
    """그날 체결에 적용할 편도 비용 비율 (수수료+슬리피지). costs.start_date 이전 체결은 0 (과거 기록 소급 안 함)."""
    c = rules.get("costs") or {}
    s = float(c.get("slippage_bps") or 0) / 1e4
    start = c.get("start_date")
    return s if s > 0 and (not start or pd.Timestamp(day) >= pd.Timestamp(str(start))) else 0.0


def _check_exit(book: pd.DataFrame, i, df: pd.DataFrame, rules: dict, holding: int) -> None:
    """열린 포지션의 손절·익절·만료 확인. 청산가는 비용만큼 불리하게(싸게) 기록한다."""
    r = book.loc[i]
    path = df[df.index >= pd.Timestamp(r["entry_date"])]
    stop, tgt = float(r["stop"]), float(r["target"])
    for k, (day, bar) in enumerate(path.iterrows()):
        ex = reason = None
        if bar["Low"] <= stop:
            ex, reason = min(stop, float(bar["Open"])) if k > 0 else stop, "손절"
        elif bar["High"] >= tgt:
            ex, reason = max(tgt, float(bar["Open"])) if k > 0 else tgt, "익절"
        elif k + 1 >= holding:
            ex, reason = float(bar["Close"]), "보유기간 만료"
        if ex is not None:
            ex *= 1 - slip_on(rules, day)
            pnl = (ex - float(r["entry"])) * float(r["shares"])
            book.loc[i, ["status", "exit_date", "exit", "exit_reason", "pnl_usd", "r_multiple"]] = [
                "closed", day.strftime("%Y-%m-%d"), round(ex, 4), reason, round(pnl, 2),
                round(pnl / float(r["risk_usd"]), 2) if float(r["risk_usd"]) else None]
            break


# ---------- 현금·총노출 한도 (C1) ----------
# 근거: 비공개 저장소 docs/게이트_노출한도_제안_2026-11-12.md 2절 (승인안 = 현금 기준 + 초과 시 수량 축소).
# 현물 원칙: 매수 금액 합계는 현금 기준 금액을 넘을 수 없다 (설정이 그보다 크면 실행을 멈춘다 — 신용 매수 금지).
GROSS_MODES = ("shrink", "reject")


def gross_limit(rules: dict) -> tuple[float | None, str]:
    """(한도 비율 0~1, 초과 처리). 설정이 없으면 (None, "") = 한도 없음(예전 동작). 이상한 값이면 멈춘다(fail closed)."""
    risk = rules.get("risk") or {}
    pct = risk.get("max_gross_exposure_pct")
    if pct is None:
        return None, ""
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(pct) or not 0 < pct <= 100:
        raise ValueError("risk.max_gross_exposure_pct 는 0 초과 100 이하 숫자여야 함 (현금을 넘는 매수 금지)")
    mode = risk.get("gross_exposure_over", "shrink")
    if mode not in GROSS_MODES:
        raise ValueError(f"risk.gross_exposure_over 는 {GROSS_MODES} 중 하나여야 함")
    return float(pct) / 100, mode


def _num(v) -> float:
    v = pd.to_numeric(v, errors="coerce")
    return float(v) if pd.notna(v) else 0.0


def cash_room_at_open(book: pd.DataFrame, day, account: float, ratio: float) -> float:
    """그날 시가 시점에 더 살 수 있는 금액 = 현금 기준 금액 × 비율 − 시가에 들고 있는 매수 금액.

    현금 기준 금액 = 시작 자금 + 그날 전에 확정된 손익. 그날 청산될 종목도 시가에는 보유 중이므로 사용 중으로 센다
    (나중에 팔릴 것을 미리 알고 자리를 비워 주지 않음 — 제안서 2-1). 연구 장부 engine.cash_of 와 같은 계산.
    """
    d = pd.Timestamp(day)
    base, used = float(account), 0.0
    for _, r in book.iterrows():
        ed = pd.to_datetime(r.get("entry_date"), errors="coerce")
        xd = pd.to_datetime(r.get("exit_date"), errors="coerce")
        if pd.notna(xd) and xd < d and r.get("status") == "closed":
            base += _num(r.get("pnl_usd"))
        if pd.notna(ed) and ed <= d and (r.get("status") == "open" or (pd.notna(xd) and xd >= d)):
            used += _num(r.get("entry")) * _num(r.get("shares"))
    return base * ratio - used


def cash_room_at_judge(book: pd.DataFrame, account: float, ratio: float, equity: float, max_pos_pct: float,
                       approved_today: list[dict]) -> float:
    """판정 단계 여유 = 현금 기준 금액 × 비율 − 보유 매수 금액 − 진입 대기 계획 금액 − 오늘 먼저 통과한 계획 금액.

    계획 금액을 모르는 진입 대기(장부의 pending, cost 없는 통과 목록)는 종목 한도 최대치로 잡는다 (보수적으로).
    """
    closed = book[book["status"] == "closed"]
    base = float(account) + float(pd.to_numeric(closed["pnl_usd"], errors="coerce").fillna(0).sum())
    op = book[book["status"] == "open"]
    used = float((pd.to_numeric(op["entry"], errors="coerce").fillna(0) * pd.to_numeric(op["shares"], errors="coerce").fillna(0)).sum())
    cap = equity * max_pos_pct / 100
    used += cap * int((book["status"] == "pending").sum())
    used += sum(float(a["cost"]) if a.get("cost") is not None else cap for a in approved_today)
    return base * ratio - used


def update_book(book: pd.DataFrame, px: dict, rules: dict, holding: int) -> pd.DataFrame:
    risk = rules["risk"]
    for i, r in book.iterrows():  # 1) 이미 보유 중인 종목 청산 확인 (새 진입 수량 계산 전에 손익 확정)
        if r["status"] == "open" and px.get(r["ticker"]) is not None:
            _check_exit(book, i, px[r["ticker"]], rules, holding)
    eq = None  # 수량 계산용 평가액 곡선 — 진입 대기가 있을 때만 계산
    ratio, over = gross_limit(rules)
    order = book.index
    if ratio is not None:   # 한도가 있으면 신호일 순서대로 진입 (먼저 통과한 것이 먼저 자리를 차지)
        order = book.sort_values("signal_date", kind="stable").index
    for i in order:  # 2) 진입 대기 → 신호 다음 거래일 시가 진입
        r = book.loc[i]
        df = px.get(r["ticker"])
        if df is None or r["status"] != "pending":
            continue
        after = df[df.index > pd.Timestamp(r["signal_date"])]
        if after.empty:
            continue
        day, o = after.index[0], float(after["Open"].iloc[0])
        a = atr(df[df.index <= pd.Timestamp(r["signal_date"])])
        fill = o * (1 + slip_on(rules, day))  # 매수가는 비용만큼 불리하게(비싸게)
        stop = o - risk["stop_atr"] * a       # 손절 가격은 시장 가격 기준 그대로
        per = fill - stop
        if eq is None:
            eq = equity_curve(book, px, rules["account_usd"])
        # 수량 기준 = 진입 전날까지의 섀도 장부 평가액 (2026-11-10: 고정 계좌 크기 → 현재 평가액)
        prior = eq[pd.to_datetime(eq["date"]) < day] if not eq.empty else eq
        equity = float(prior["equity"].iloc[-1]) if len(prior) else float(rules["account_usd"])
        sc = float(r["risk_scale"]) if pd.notna(r.get("risk_scale")) else 1.0
        shares = math.floor(min(equity * risk["risk_per_trade_pct"] * sc / 100 / per,
                                equity * risk["max_position_pct"] / 100 / fill)) if per > 0 else 0
        why = "수량 0 (진입 취소)"
        if ratio is not None and shares >= 1:   # 현금·총노출 한도: 그날 시가 시점 여유 안에서만
            room = cash_room_at_open(book, day, rules["account_usd"], ratio)
            if over == "shrink":
                shares = min(shares, math.floor(max(room, 0.0) / fill))
                why = "수량 0 (현금·총노출 한도)" if shares < 1 else why
            elif shares * fill > room:
                shares, why = 0, "진입 거절 (현금·총노출 한도)"
        if shares < 1:
            book.loc[i, ["status", "exit_reason"]] = ["closed", why]
            continue
        book.loc[i, ["status", "entry_date", "entry", "stop", "target", "shares", "risk_usd"]] = [
            "open", day.strftime("%Y-%m-%d"), round(fill, 4), round(stop, 4),
            round(fill + risk["reward_risk"] * per, 4), shares, round(shares * per, 2)]
        _check_exit(book, i, df, rules, holding)
    return book


def freeze_equity(new_eq: pd.DataFrame, path: Path = EQUITY) -> pd.DataFrame:
    """자산 기록 날짜별 고정 (2026-11-25, 2026-11-12 사용자 승인 — docs/자산기록_고정_제안_2026-11-12.md 3절 1).

    이미 기록된 날짜의 자산 줄은 다시 계산하지 않는다. 기존 파일의 줄은 그대로 두고, 마지막 기록 날짜보다 뒤 날짜의
    줄만 새 계산값으로 덧붙인다. 지난 기록(적용 전)은 고치지 않는다.
    왜: 배당락이 생기면 조정가 시세의 과거 종가가 낮아져 지난 날짜 자산이 다시 계산되며 바뀌었다
    (재점검 11-11~11-18 장부 원본 대조 0.1%p 초과 — reports/게이트_재점검_2026-11-25.md 1-1).
    실전 게이트 저장 경로(main)에서만 쓴다. 리허설·연구 도구가 부르는 equity_curve 는 그대로다.
    """
    if new_eq.empty or not path.exists() or path.stat().st_size == 0:
        return new_eq
    old = read_csv(path)
    if old.empty or "date" not in old.columns:
        return new_eq
    old = old[["date", "equity"]].copy()
    last = str(old["date"].astype(str).max())
    add = new_eq[new_eq["date"].astype(str) > last][["date", "equity"]]
    return pd.concat([old, add], ignore_index=True)


def equity_curve(book: pd.DataFrame, px: dict, account: float) -> pd.DataFrame:
    if BENCH not in px:
        return pd.DataFrame()
    idx = px[BENCH].index
    pos = book[book["status"].isin(["open", "closed"]) & book["entry_date"].notna()]
    if pos.empty:
        return pd.DataFrame({"date": [idx[-1].strftime("%Y-%m-%d")], "equity": [account]})
    start = pd.Timestamp(pos["entry_date"].min())
    rows = []
    for day in idx[idx >= start]:
        eq = account
        for _, r in pos.iterrows():
            ent = pd.Timestamp(r["entry_date"])
            if day < ent:
                continue
            ex = pd.Timestamp(r["exit_date"]) if pd.notna(r["exit_date"]) else None
            if ex is not None and day >= ex:
                eq += float(r["pnl_usd"])
            else:
                # 그날 시세가 없으면 직전 확정 종가로 평가 (2026-11-10: 예전에는 그 종목 평가손익이 통째로 빠졌다).
                # 시세를 아예 못 받은 종목은 장부에 남은 직전 현재가(last), 그것도 없으면 매수가(손익 0)로 평가.
                df = px.get(r["ticker"])
                prev = df[df.index <= day] if df is not None else None
                if prev is not None and len(prev):
                    c = float(prev["Close"].iloc[-1])
                else:
                    v = pd.to_numeric(r.get("last"), errors="coerce")
                    c = float(v) if pd.notna(v) else float(r["entry"])
                eq += (c - float(r["entry"])) * float(r["shares"])
        rows.append({"date": day.strftime("%Y-%m-%d"), "equity": round(eq, 2)})
    return pd.DataFrame(rows)


def kill_switch(eq: pd.DataFrame, rules: dict) -> dict:
    risk = rules["risk"]
    st = {"halted": False, "reasons": [], "day_pct": None, "week_pct": None, "dd_pct": None}
    if eq.empty:
        return st
    e = eq.copy()
    e["date"] = pd.to_datetime(e["date"])
    last = e.iloc[-1]
    if len(e) >= 2:
        st["day_pct"] = round((last["equity"] / e.iloc[-2]["equity"] - 1) * 100, 2)
    wk = e[e["date"] < last["date"] - pd.Timedelta(days=last["date"].weekday())]
    base = wk.iloc[-1]["equity"] if not wk.empty else e.iloc[0]["equity"]
    st["week_pct"] = round((last["equity"] / base - 1) * 100, 2)
    reset = risk.get("halt_reset_date")
    since = e[e["date"] >= pd.Timestamp(str(reset))] if reset else e
    peak = max(since["equity"].max() if not since.empty else last["equity"], rules["account_usd"] if not reset else 0)
    st["dd_pct"] = round((last["equity"] / peak - 1) * 100, 2) if peak else 0.0
    if st["day_pct"] is not None and st["day_pct"] <= -risk["daily_loss_halt_pct"]:
        st["reasons"].append(f"일일 손실 {st['day_pct']}% (한도 -{risk['daily_loss_halt_pct']}%)")
    if st["week_pct"] <= -risk["weekly_loss_halt_pct"]:
        st["reasons"].append(f"주간 손실 {st['week_pct']}% (한도 -{risk['weekly_loss_halt_pct']}%)")
    if st["dd_pct"] <= -risk["max_drawdown_halt_pct"]:
        st["reasons"].append(f"고점 대비 {st['dd_pct']}% (한도 -{risk['max_drawdown_halt_pct']}%, 사용자 해제 필요)")
    st["halted"] = bool(st["reasons"])
    st["equity"] = float(last["equity"])
    return st


# CAGR 을 '참고(기간 짧음)' 으로 표시하는 기준 일수는 비공개 firm/engine_params.yaml (며칠 성적을 1년으로 늘린 값이라 크게 흔들림)


def perf_stats(values, base: float) -> dict:
    """시작 이후 성적: 총 수익률(시작 대비 누적)·CAGR(연환산)·MDD(시작 값도 고점으로 침). values = 날짜순 종가/평가액."""
    v = [float(x) for x in values if pd.notna(x)]
    if not v or not base:
        return {"days": 0, "total_ret_pct": None, "cagr_pct": None, "mdd_pct": None}
    s = pd.Series([float(base)] + v)
    tot = float(s.iloc[-1] / base - 1)
    cagr = ((1 + tot) ** (252 / len(v)) - 1) * 100 if tot > -1 else None
    mdd = float((s / s.cummax() - 1).min() * 100)
    return {"days": len(v), "total_ret_pct": round(tot * 100, 2), "cagr_pct": round(cagr, 1) if cagr is not None else None,
            "mdd_pct": round(mdd, 2), "calmar": round(cagr / abs(mdd), 2) if cagr is not None and mdd < 0 else None}


def trade_stats(book: pd.DataFrame) -> dict:
    """청산 거래 공통 지표 (docs/공통지표.md): 거래 수·승률·손익비(평균 이익÷평균 손실)·PF(총이익÷총손실)·평균 R."""
    cl = book[(book["status"] == "closed") & book["pnl_usd"].notna()]
    pnl, r = pd.to_numeric(cl["pnl_usd"], errors="coerce"), pd.to_numeric(cl["r_multiple"], errors="coerce")
    wins, loss = pnl[pnl > 0], pnl[pnl < 0]
    return {"n": int(len(cl)), "win_pct": round(float((pnl > 0).mean() * 100), 1) if len(cl) else None,
            "payoff": round(float(wins.mean() / -loss.mean()), 2) if len(wins) and len(loss) else None,
            "profit_factor": round(float(wins.sum() / -loss.sum()), 2) if len(loss) else None,
            "avg_r": round(float(r.mean()), 2) if len(cl) and r.notna().any() else None}


# ---------- 판정 ----------
def judge(t: str, signal: str, df: pd.DataFrame | None, m: dict, book: pd.DataFrame, rules: dict,
          holding: int, ks: dict, approved_today: list[dict], reg: dict | None = None) -> tuple[list[str], list[str], dict]:
    comp, risk = rules["compliance"], dict(rules["risk"])
    fails, warns, plan = [], [], {}
    scale = (reg or {}).get("scale", 1.0)
    if reg and reg.get("state") == "block":
        fails.append(reg["label"])
    elif scale < 1.0:  # 주의 구간: 위험 한도를 비율대로 축소
        risk["risk_per_trade_pct"] *= scale
        risk["max_open_risk_pct"] *= scale
        risk["max_positions"] = max(1, int(risk["max_positions"] * scale))
        warns.append(reg["label"])

    # 컴플라이언스
    if t in set(comp.get("restricted") or []):
        fails.append("금지 종목")
    if m.get("veto"):
        fails.append(f"실적 악재 거부권 (earnings-ai {m['veto']['score']:+.0f}점, {m['veto']['date']})")
    if df is None or len(df) < 30:
        fails.append("가격 데이터 없음")
        return fails, warns, plan
    last_day = df.index[-1]
    age = MC.count(last_day, signal)
    if age > comp["max_data_age_days"]:
        fails.append(f"가격 데이터 오래됨 ({last_day:%m-%d})")
    close = float(df["Close"].iloc[-1])
    if close < comp["min_price"]:
        fails.append(f"주가 ${close:.2f} < ${comp['min_price']}")
    dv = float((df["Close"] * df["Volume"]).tail(20).mean()) / 1e6
    if dv < comp["min_dollar_volume_m"]:
        fails.append(f"거래대금 ${dv:.1f}M < ${comp['min_dollar_volume_m']}M")
    if comp.get("earnings_blackout"):
        end = pd.Timestamp(MC.add(signal, holding + 1))
        if m.get("earnings") is None:
            (fails if comp.get("unknown_earnings") == "reject" else warns).append("실적일 확인 불가")
        elif pd.Timestamp(signal) < pd.Timestamp(m["earnings"]) <= end:
            fails.append(f"보유 기간 중 실적 발표 ({m['earnings']:%m-%d})")
    live = book[book["status"].isin(["open", "pending"])]
    if t in set(live["ticker"]) or t in {a["ticker"] for a in approved_today}:
        fails.append("이미 보유·진입 대기 중 (중복)")
    closed = book[(book["ticker"] == t) & book["exit_date"].notna()]
    if not closed.empty:
        gap = MC.count(closed["exit_date"].max(), signal)
        if gap < comp["reentry_cooldown_days"]:
            fails.append(f"재진입 금지 기간 ({gap}/{comp['reentry_cooldown_days']}거래일)")

    # 리스크
    if ks["halted"]:
        fails.append("킬스위치: " + "; ".join(ks["reasons"]))
    a = atr(df)
    atr_pct = a / close * 100
    if atr_pct > risk["max_atr_pct"]:
        fails.append(f"변동성 과다 (ATR {atr_pct:.1f}% > {risk['max_atr_pct']}%)")
    equity = ks.get("equity") or rules["account_usd"]
    per = risk["stop_atr"] * a
    shares = math.floor(min(equity * risk["risk_per_trade_pct"] / 100 / per, equity * risk["max_position_pct"] / 100 / close)) if per > 0 else 0
    risk_usd = shares * per
    plan = {"entry_plan": round(close, 2), "stop_plan": round(close - per, 2),
            "target_plan": round(close + risk["reward_risk"] * per, 2), "shares_plan": shares,
            "risk_usd": round(risk_usd, 2), "atr_pct": round(atr_pct, 2), "rr": risk["reward_risk"],
            "risk_scale": scale if scale > 0 else 1.0}
    ratio, over = gross_limit(rules)
    cash_fail = False
    if ratio is not None and shares >= 1:   # 현금·총노출 한도 (판정 단계)
        room = cash_room_at_judge(book, rules["account_usd"], ratio, equity, risk["max_position_pct"], approved_today)
        if over == "shrink":
            shares = min(shares, math.floor(max(room, 0.0) / close))
            cash_fail = shares < 1
            if cash_fail:
                fails.append(f"현금·총노출 한도 (여유 ${room:,.0f})")
        elif shares * close > room:
            cash_fail = True
            fails.append(f"현금·총노출 한도 (계획 ${shares * close:,.0f} > 여유 ${room:,.0f})")
        risk_usd = shares * per
        plan.update(shares_plan=shares, risk_usd=round(risk_usd, 2))
    if shares < 1 and not cash_fail:
        fails.append("수량 0 (손절폭 대비 계좌가 작음)")
    open_risk = float(pd.to_numeric(live["risk_usd"], errors="coerce").fillna(0).sum()) + sum(x["risk_usd"] for x in approved_today)
    if (open_risk + risk_usd) / equity * 100 > risk["max_open_risk_pct"]:
        fails.append(f"총 노출 위험 {(open_risk + risk_usd) / equity * 100:.2f}% > {risk['max_open_risk_pct']}%")
    n_live = len(live) + len(approved_today)
    if n_live + 1 > risk["max_positions"]:
        fails.append(f"보유 종목 수 한도 ({n_live}/{risk['max_positions']})")
    sec = m.get("sector")
    if sec:
        same = int((live["sector"] == sec).sum()) + sum(1 for x in approved_today if x.get("sector") == sec)
        if same + 1 > risk["max_per_sector"]:
            fails.append(f"섹터 쏠림 ({sec} {same}/{risk['max_per_sector']})")
    else:
        warns.append("섹터 확인 불가")
    return fails, warns, plan


def main() -> None:
    rules = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    params = yaml.safe_load(TUNABLE.read_text(encoding="utf-8"))
    holding = int(params["holding_days"])
    book = load_book()
    signal, tickets = make_tickets(params, rules)
    done = set(read_csv(LOG)["signal_date"].astype(str)) if LOG.exists() and LOG.stat().st_size > 0 else set()
    new = tickets if signal and signal not in done else pd.DataFrame()

    recent = book[(book["status"] != "closed") | (pd.to_datetime(book["exit_date"], errors="coerce") >= pd.Timestamp.today() - pd.Timedelta(days=200))]
    px = download(list(recent["ticker"].dropna()) + (list(new["ticker"]) if not new.empty else []))
    px, cut = drop_unsettled(px)
    if cut:
        print(f"  장 마감 전 실행 — 확정 전인 오늘 일봉을 빼고 계산 ({len(cut)}종목). 오늘 진입·청산·자산 기록은 장 마감 후 실행에서 처리")
    import freshness as FR   # 수리 ④ (scripts/freshness.py)
    px, fut = FR.drop_future(px)   # 23시간 거래 대비 (2026-11-30): 기대 거래일 뒤 날짜의 미완성 봉은 버림
    if fut:
        print(f"  기대 거래일 뒤 날짜 봉(야간 세션 미완성 봉)을 빼고 계산 ({len(fut)}종목). 그 날짜는 다음 실행에서 확정 값으로 처리")
    if BENCH in px:   # 시세 신선도 (2026-11-29): 받아야 할 거래일 봉이 없으면 하루 전 시세로 판정·기록하지 않음
        fresh = FR.check(px, signal, not new.empty)
        FR.print_table(fresh)
        if fresh["status"] != "ok":
            FR.record(fresh)
        if fresh["status"] == "시세 없음":
            print("게이트: 시세 없음 — 판정·진입·청산·자산 기록을 하지 않고 끝냄 (장부 그대로, 다음 실행에서 다시)")
            return
        if fresh["status"] == "판정 늦음":
            new = pd.DataFrame()
    book = update_book(book, px, rules, holding)
    for i, r in book.iterrows():  # 보유 포지션 현재가 (대시보드 표시용)
        if r["status"] == "open" and r["ticker"] in px:
            book.loc[i, "last"] = round(float(px[r["ticker"]]["Close"].iloc[-1]), 4)
    if BENCH not in px:   # 기준 지수가 없으면 자산 기록을 만들 수 없다 — 빈 기록으로 덮어쓰지 않고 실패로 끝낸다
        raise RuntimeError(f"{BENCH} 시세를 받지 못함 — 장부를 바꾸지 않고 중단 (다음 실행에서 다시 계산)")
    missing = px_missing(book, px)
    for m in missing:
        print(f"::warning::시세 못 받음: {m['ticker']} — {m.get('basis') or '직전 확정 종가'} ${m['price']}"
              f"{' (' + m['asof'] + ')' if m['asof'] else ''} 로 평가")
    eq = freeze_equity(equity_curve(book, px, rules["account_usd"]))   # 지난 날짜 줄은 고정 (2026-11-25)
    ks = kill_switch(eq, rules)
    reg = regime(px.get(BENCH), rules.get("regime"))

    vetoes = load_vetoes()
    rows, approved, pending_rows = [], [], []
    if not new.empty:
        for _, t in new.iterrows():
            m = meta(t["ticker"])
            m["veto"] = veto_for(vetoes, t["ticker"], signal, rules["compliance"].get("earnings_veto"))
            fails, warns, plan = judge(t["ticker"], signal, px.get(t["ticker"]), m, book, rules, holding, ks, approved, reg)
            ok = not fails
            row = {"signal_date": signal, "ticker": t["ticker"], "composite": round(float(t["composite"]), 3),
                   "depts": t["depts"], "decision": "통과" if ok else "거절", "fails": " | ".join(fails),
                   "warns": " | ".join(warns), "sector": m.get("sector"),
                   "earnings": str(m["earnings"]) if m.get("earnings") else None, **plan}
            rows.append(row)
            if ok:
                approved.append({"ticker": t["ticker"], "sector": m.get("sector"), "risk_usd": plan.get("risk_usd", 0),
                                 "cost": plan.get("shares_plan", 0) * plan.get("entry_plan", 0)})
                row_b = {c: None for c in BOOK_COLS} | {
                    "id": f"{signal}-{t['ticker']}", "ticker": t["ticker"], "sector": m.get("sector"),
                    "signal_date": signal, "status": "pending", "risk_usd": plan.get("risk_usd"), "depts": t["depts"],
                    "risk_scale": plan.get("risk_scale", 1.0)}
                pending_rows.append(row_b)  # 판정이 끝난 뒤 한꺼번에 장부에 넣음 (같은 날 티켓끼리 이중 계산 방지)
        if pending_rows:
            book = pd.concat([book, pd.DataFrame(pending_rows, columns=BOOK_COLS)], ignore_index=True).astype(object)
        TICKETS.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_csv(TICKETS / f"{signal}.csv", index=False)
        log = pd.concat([read_csv(LOG), pd.DataFrame(rows)], ignore_index=True)
        LOG.parent.mkdir(parents=True, exist_ok=True)
        log.to_csv(LOG, index=False)

    BOOK.parent.mkdir(parents=True, exist_ok=True)
    book.to_csv(BOOK, index=False)
    eq.to_csv(EQUITY, index=False)
    prev = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    start_date = prev.get("start_date") or (eq["date"].iloc[0] if not eq.empty else signal)
    spy_ret, spy_perf = None, perf_stats([], 0)
    if start_date and BENCH in px:
        sp_all = px[BENCH]["Close"]
        sp = sp_all[sp_all.index >= pd.Timestamp(start_date)]
        if len(sp):
            # 2026-11-06 수정: 계좌는 시작일 시가 진입이라 SPY 기준도 전날 종가로 맞춤
            before = sp_all[sp_all.index < pd.Timestamp(start_date)]
            base = float(before.iloc[-1]) if len(before) else float(sp.iloc[0])
            spy_ret = round((float(sp.iloc[-1]) / base - 1) * 100, 2)
            spy_perf = perf_stats(sp.values, base)
    acct_ret = round((ks.get("equity", rules["account_usd"]) / rules["account_usd"] - 1) * 100, 2)
    acct_perf = perf_stats(eq["equity"].values if not eq.empty and start_date else [], rules["account_usd"])
    perf = {"days": acct_perf["days"], "cagr_short": acct_perf["days"] < EP.param("cagr_min_days"), "cagr_min_days": EP.param("cagr_min_days"),
            "account": acct_perf, "spy": spy_perf, "trades": trade_stats(book)}
    STATE.write_text(json.dumps({"updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                 "start_date": start_date, "account_ret_pct": acct_ret, "spy_ret_pct": spy_ret,
                                 "mode": rules.get("mode", "shadow"), "signal_date": signal, **ks, "regime": reg, "perf": perf,
                                 "px_missing": missing},
                                ensure_ascii=False, indent=1), encoding="utf-8")
    n_ok = sum(r["decision"] == "통과" for r in rows)
    print(f"게이트 ({rules.get('mode')}): 신호일 {signal}, 티켓 {len(rows)}건 중 통과 {n_ok}, 거절 {len(rows) - n_ok}"
          + (" (이미 판정한 신호일 — 장부만 갱신)" if signal in done else ""))
    print(f"가상 계좌 ${ks.get('equity', rules['account_usd']):,.0f}, 킬스위치 {'발동: ' + '; '.join(ks['reasons']) if ks['halted'] else '정상'}")
    f = lambda v, d=2: "–" if v is None else f"{v:+.{d}f}%"
    print(f"시작({start_date}) 이후 {perf['days']}거래일 — 총 수익률 {f(acct_perf['total_ret_pct'])} (SPY {f(spy_perf['total_ret_pct'])})"
          f" · CAGR {f(acct_perf['cagr_pct'], 1)} (SPY {f(spy_perf['cagr_pct'], 1)}){' [참고: 기간 짧음]' if perf['cagr_short'] else ''}"
          f" · MDD {f(acct_perf['mdd_pct'])} (SPY {f(spy_perf['mdd_pct'])})")
    ts = perf["trades"]
    print(f"칼마(CAGR÷|MDD|) {acct_perf['calmar'] if acct_perf['calmar'] is not None else '–'} · 청산 {ts['n']}건, 승률 {ts['win_pct'] if ts['win_pct'] is not None else '–'}%, "
          f"손익비 {ts['payoff'] or '–'}, PF {ts['profit_factor'] if ts['profit_factor'] is not None else '–'}")
    print(f"시장 국면: {reg['label']}")


if __name__ == "__main__":
    main()
