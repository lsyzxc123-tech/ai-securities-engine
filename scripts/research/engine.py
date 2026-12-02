"""연구용 장부 계산기 (읽기 전용, AI 호출 없음) — 기능 1(거절 종목 가상 진입)·2(대안 규칙 장부)·4(MAE/MFE)의 공통 엔진.

원칙
  - 게이트(scripts/gate.py)는 import 해서 읽기만 한다 (G.atr, G.slip_on, G.kill_switch, G.perf_stats). 고치지 않는다.
  - 가격은 배당 조정 안 한 실제 가격 (auto_adjust=False). 손절·익절·MAE/MFE 판정도 같은 가격.
  - 하루씩 앞으로만 간다. 지난 날짜는 다시 계산하지 않는다 (상태는 data/research/state.json 에 이어서 저장).
  - 체결 규칙은 게이트와 같다: 진입 = 신호 다음 거래일 시가(+비용), 손절가 = 시가 − stop_atr × ATR(신호일까지),
    익절가 = 매수가 + reward_risk × (매수가 − 손절가), 같은 날 손절·익절이 모두 닿으면 손절, 보유기간 만료는 종가.
  - 수량: 비용 적용일(costs.start_date) 전 진입은 시작 자산 기준, 그 뒤는 진입 전날 평가액 기준 (scripts/diag_reconcile.py 와 같음).

대체·예외 (docs/research/방법.md 에 같은 내용)
  - 알려진 매수가 오류 거래(data/known_entry_errors.json)는 장부에 기록된 매수가(전날 시가, 알려진 운영 오류)를 그대로 쓴다. 표시: anchor.
  - 대안 장부의 재판정: 장부 상태와 무관한 거절 사유(실적 발표·변동성 등)는 게이트 로그 그대로,
    장부 상태에 따라 달라지는 사유(중복·재진입·킬스위치·수량 0·총 위험·종목 수·섹터)만 그 장부 상태로 다시 계산한다.
  - 현금 한도(V1·V3)는 아직 게이트 코드가 없다. docs/게이트_노출한도_제안_2026-11-12.md 2-1 을 따라 구현했다.
"""
import math
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gate as G  # noqa: E402  (읽기 전용)

POLICIES = {
    "V0": {"label": "현재 규칙 (검증용)", "max_position_pct": None, "cash": None, "follow_log": True},
    "V1": {"label": "종목당 12% + 매수 금액 ≤ 현금 + 초과 시 수량 축소 (승인안)", "max_position_pct": 12.0, "cash": "shrink"},
    "V2": {"label": "종목당 12%만", "max_position_pct": 12.0, "cash": None},
    "V3": {"label": "종목당 12% + 매수 금액 ≤ 현금 + 초과 시 거절", "max_position_pct": 12.0, "cash": "reject"},
}
# 알려진 매수가 오류 거래: 장부에 기록된 매수가 (docs/장부_원본대조_2026-11-10.md 3절 — 전날 시가가 기록된 운영 오류. 장부는 고치지 않음)
import known_errors  # noqa: E402
ANCHOR = known_errors.anchors()   # 목록은 비공개 저장소 data/known_entry_errors.json
V0_TOL_PP = 0.1
STATE_DEP = ("이미 보유", "재진입 금지", "킬스위치", "수량 0", "총 노출 위험", "보유 종목 수 한도", "섹터 쏠림")
CATS = [("이미 보유", "중복"), ("총 노출 위험", "총 위험 한도"), ("보유 종목 수 한도", "종목 수 한도"), ("섹터 쏠림", "섹터 쏠림"),
        ("보유 기간 중 실적", "실적 발표 예정"), ("변동성 과다", "변동성 과다"), ("실적 악재 거부권", "실적 악재 거부권"),
        ("재진입 금지", "재진입 금지"), ("킬스위치", "킬스위치"), ("수량 0", "수량 0"), ("하락장", "하락장 방어"),
        ("금지 종목", "금지 종목"), ("가격 데이터", "가격 데이터"), ("주가 $", "최소 주가"), ("거래대금", "거래대금"),
        ("실적일 확인 불가", "실적일 확인 불가")]
DUP = "중복"


def split_fails(s) -> list[str]:
    return [x.strip() for x in str(s).split("|") if x.strip()] if isinstance(s, str) else []


def categories(fails) -> list[str]:
    out = []
    for f in split_fails(fails):
        c = next((name for key, name in CATS if f.startswith(key)), "기타")
        if c not in out:
            out.append(c)
    return out


def _num(v, default=None):
    v = pd.to_numeric(v, errors="coerce")
    return float(v) if pd.notna(v) else default


def new_trade(row, shares_plan=None, risk_usd=None) -> dict:
    px, stop = _num(row.get("entry_plan")), _num(row.get("stop_plan"))
    sp = _num(row.get("shares_plan"), 0) if shares_plan is None else shares_plan
    return {"id": f"{row['signal_date']}-{row['ticker']}", "ticker": row["ticker"],
            "sector": row.get("sector") if isinstance(row.get("sector"), str) else None,
            "signal": str(row["signal_date"]), "status": "pending", "scale": _num(row.get("risk_scale"), 1.0),
            "plan_px": px, "plan_per": (px - stop) if px is not None and stop is not None else None, "plan_shares": sp,
            "risk_usd": _num(row.get("risk_usd"), 0.0) if risk_usd is None else risk_usd,
            "entry_date": None, "entry": None, "stop": None, "target": None, "shares": 0, "rule_shares": 0, "per": None,
            "exit_date": None, "exit": None, "reason": None, "pnl": None, "r": None, "k": 0,
            "last_close": None, "last_date": None, "mae_px": None, "mae_date": None, "mfe_px": None, "mfe_date": None,
            "both_hit": None, "anchor": False, "note": ""}


def bar_of(px: dict, ticker: str, day: pd.Timestamp):
    df = px.get(ticker)
    return df.loc[day] if df is not None and day in df.index else None


def enter(t: dict, day: pd.Timestamp, df: pd.DataFrame, rules: dict, eq_base: float, maxpos: float,
          cash_avail: float | None = None, cash_mode: str | None = None) -> float:
    """진입 대기 → 신호 다음 거래일 시가 진입. 반환: 쓴 매수 금액. (게이트 update_book 의 진입 부분과 같은 계산)"""
    sig = pd.Timestamp(t["signal"])
    after = df[df.index > sig]
    if after.empty or after.index[0] > day:
        return 0.0
    if after.index[0] < day:   # 진입일을 지나쳤다 (그날 처리 때 시세가 없었음) — 추정 진입은 하지 않는다
        t.update(status="cancelled", reason="진입일 시세 없음 (N/A)", exit_date=day.strftime("%Y-%m-%d"))
        return 0.0
    risk = rules["risk"]
    o = float(after["Open"].iloc[0])
    if t["id"] in ANCHOR:
        o, t["anchor"] = ANCHOR[t["id"]], True
        t["note"] = "장부 기록 매수가 사용 (11-05 운영 오류, 실제 시가 아님)"
    a = G.atr(df[df.index <= sig])
    fill = round(o * (1 + G.slip_on(rules, day)), 4)
    stop = round(o - risk["stop_atr"] * a, 4)
    per = fill - stop
    sh = math.floor(min(eq_base * risk["risk_per_trade_pct"] * t["scale"] / 100 / per, eq_base * maxpos / 100 / fill)) if per > 0 else 0
    rule_sh, why = sh, "수량 0 (진입 취소)"
    if cash_mode == "shrink" and sh >= 1:
        sh = min(sh, math.floor(max(cash_avail, 0.0) / fill))
        why = "수량 0 (현금 한도)" if sh < 1 else why
    elif cash_mode == "reject" and sh >= 1 and sh * fill > cash_avail:
        sh, why = 0, "진입 거절 (현금 한도)"
    if sh < 1:
        t.update(status="cancelled", reason=why, exit_date=day.strftime("%Y-%m-%d"), rule_shares=rule_sh)
        return 0.0
    t.update(status="open", entry_date=day.strftime("%Y-%m-%d"), entry=fill, stop=stop, per=round(per, 4),
             target=round(fill + risk["reward_risk"] * per, 4), shares=sh, rule_shares=rule_sh, risk_usd=round(sh * per, 2), k=0)
    return sh * fill


def step_open(t: dict, day: pd.Timestamp, bar, rules: dict, holding: int) -> None:
    """보유 종목 하루 진행: 손절·익절·만료 판정(게이트 _check_exit 와 같음) + MAE/MFE 갱신."""
    ds = day.strftime("%Y-%m-%d")
    op, hi, lo, cl = (float(bar[c]) for c in ("Open", "High", "Low", "Close"))
    k = t["k"]
    raw = reason = None
    hit_s, hit_t = lo <= t["stop"], hi >= t["target"]
    if hit_s:
        raw, reason = (min(t["stop"], op) if k > 0 else t["stop"]), "손절"
    elif hit_t:
        raw, reason = (max(t["target"], op) if k > 0 else t["target"]), "익절"
    elif k + 1 >= holding:
        raw, reason = cl, "보유기간 만료"
    if hit_s and hit_t:
        t["both_hit"] = ds   # 장중 순서를 알 수 없음 → 게이트 규칙대로 손절 처리, '순서 불명' 표시
    # MAE/MFE: 청산일에는 청산 뒤의 가격을 겪지 않았으므로, 손절일의 고가·익절일의 저가는 넣지 않는다 (시가는 청산 전이 확실하므로 넣음)
    lo_eff, hi_eff = lo, hi
    if reason == "손절":
        lo_eff, hi_eff = raw, (op if k > 0 else None)
    elif reason == "익절":
        hi_eff, lo_eff = raw, (op if k > 0 else None)
    if lo_eff is not None and (t["mae_px"] is None or lo_eff < t["mae_px"]):
        t["mae_px"], t["mae_date"] = round(lo_eff, 4), ds
    if hi_eff is not None and (t["mfe_px"] is None or hi_eff > t["mfe_px"]):
        t["mfe_px"], t["mfe_date"] = round(hi_eff, 4), ds
    t.update(k=k + 1, last_close=cl, last_date=ds)
    if raw is not None:
        ex = round(raw * (1 - G.slip_on(rules, day)), 4)
        pnl = round((ex - t["entry"]) * t["shares"], 2)
        t.update(status="closed", exit_date=ds, exit=ex, reason=reason, pnl=pnl,
                 r=round(pnl / t["risk_usd"], 2) if t["risk_usd"] else None)


def pnl_of(t: dict) -> float:
    """그 거래가 자산에 준 손익 (청산 = 확정, 보유 = 마지막 확정 종가 평가)."""
    if t["status"] == "closed":
        return float(t["pnl"])
    if t["status"] == "open" and t["last_close"] is not None:
        return (t["last_close"] - t["entry"]) * t["shares"]
    return 0.0


def cash_of(b: dict, account: float) -> float:
    return account + sum(t["pnl"] for t in b["trades"] if t["status"] == "closed") \
        - sum(t["entry"] * t["shares"] for t in b["trades"] if t["status"] == "open")


def new_book() -> dict:
    return {"trades": [], "equity": [], "cash_min": None}


def step_book(b: dict, pol: dict, day: pd.Timestamp, px: dict, rules: dict, holding: int, eq_base_override: float | None = None) -> dict:
    """장부 하루 진행. 순서는 게이트와 같다: ① 보유 종목 청산 확인 → ② 진입 대기 진입(+당일 청산 확인) → ③ 종가 평가.

    현금 한도의 '쓸 수 있는 현금'은 그날 시가 시점 기준이다: 그날 청산될 종목도 시가에는 보유 중이므로 ①의 청산 대금은 넣지 않는다.
    """
    account = float(rules["account_usd"])
    ds = day.strftime("%Y-%m-%d")
    cost_start = (rules.get("costs") or {}).get("start_date")
    prev_eq = b["equity"][-1][1] if b["equity"] else account
    eq_base = account if (cost_start and day < pd.Timestamp(str(cost_start))) else prev_eq
    if eq_base_override is not None:
        eq_base = eq_base_override
    cash_open = cash_of(b, account)
    warn = []
    for t in b["trades"]:
        if t["status"] != "open":
            continue
        bar = bar_of(px, t["ticker"], day)
        if bar is None:
            warn.append(t["ticker"])   # 그날 일봉 없음 → 판정 안 함, 직전 확정 종가로 평가 (게이트와 같음)
            continue
        step_open(t, day, bar, rules, holding)
    maxpos = pol.get("max_position_pct") or rules["risk"]["max_position_pct"]
    spent = 0.0
    for t in b["trades"]:
        if t["status"] != "pending" or px.get(t["ticker"]) is None:
            continue
        spent += enter(t, day, px[t["ticker"]], rules, eq_base, maxpos, cash_open - spent, pol.get("cash"))
        if t["status"] == "open":
            step_open(t, day, bar_of(px, t["ticker"], day), rules, holding)
    held = [t for t in b["trades"] if t["status"] == "open"]
    if not b["equity"] and not any(t["entry_date"] for t in b["trades"]):
        return {"date": ds, "equity": None}   # 첫 진입 전 — 게이트처럼 자산 줄을 만들지 않는다
    eq = round(account + sum(pnl_of(t) for t in b["trades"]), 2)
    b["equity"].append([ds, eq])
    cash_entries, cash_close = cash_open - spent, cash_of(b, account)
    b["cash_min"] = min(x for x in (b["cash_min"], cash_entries, cash_close) if x is not None)
    st = G.perf_stats([e for _, e in b["equity"]], account)
    return {"date": ds, "equity": eq, "ret_pct": st["total_ret_pct"], "mdd_pct": st["mdd_pct"],
            "cash_after_entries": round(cash_entries, 2), "cash_close": round(cash_close, 2), "cash_min_to_date": round(b["cash_min"], 2),
            "n_open": len(held), "invested": round(sum(t["entry"] * t["shares"] for t in held), 2), "px_warn": " ".join(warn)}


def judge(b: dict, pol: dict, row, rules: dict, approved: list[dict]) -> tuple[list[str], dict]:
    """그 장부 상태로 다시 판정. 반환: (거절 사유, 계획). 장부 상태와 무관한 사유는 로그 값을 그대로 쓴다 (G.judge 의 뒤쪽 절반과 같은 계산)."""
    comp, risk = rules["compliance"], dict(rules["risk"])
    account = float(rules["account_usd"])
    fails = [f for f in split_fails(row.get("fails")) if not f.startswith(STATE_DEP)]
    scale = _num(row.get("risk_scale"), 1.0)
    if 0 < scale < 1.0:
        risk["risk_per_trade_pct"] *= scale
        risk["max_open_risk_pct"] *= scale
        risk["max_positions"] = max(1, int(risk["max_positions"] * scale))
    t, signal = row["ticker"], str(row["signal_date"])
    live = [x for x in b["trades"] if x["status"] in ("open", "pending")]
    if t in {x["ticker"] for x in live} or t in {a["ticker"] for a in approved}:
        fails.append("이미 보유·진입 대기 중 (중복)")
    ex = [x["exit_date"] for x in b["trades"] if x["ticker"] == t and x["status"] == "closed"]
    if ex:
        gap = len(pd.bdate_range(pd.Timestamp(max(ex)), pd.Timestamp(signal))) - 1
        if gap < comp["reentry_cooldown_days"]:
            fails.append(f"재진입 금지 기간 ({gap}/{comp['reentry_cooldown_days']}거래일)")
    ks = G.kill_switch(pd.DataFrame(b["equity"], columns=["date", "equity"]), rules)
    if ks["halted"]:
        fails.append("킬스위치: " + "; ".join(ks["reasons"]))
    close, stop = _num(row.get("entry_plan")), _num(row.get("stop_plan"))
    if close is None or stop is None:
        return fails or ["계획 값 없음 (N/A)"], {}
    equity = ks.get("equity") or account
    per = close - stop
    maxpos = pol.get("max_position_pct") or risk["max_position_pct"]
    shares = math.floor(min(equity * risk["risk_per_trade_pct"] / 100 / per, equity * maxpos / 100 / close)) if per > 0 else 0
    if pol.get("cash") and shares >= 1:   # 판정 단계 현금 한도: 현금 − 진입 대기 계획 금액 − 오늘 먼저 통과한 계획 금액
        room = cash_of(b, account) - sum((x["plan_px"] or 0) * (x["plan_shares"] or 0) for x in live if x["status"] == "pending") \
            - sum(a["notional"] for a in approved)
        if pol["cash"] == "shrink":
            shares = min(shares, math.floor(max(room, 0.0) / close))
            if shares < 1:
                fails.append(f"현금 한도 (여유 ${room:,.0f})")
        elif shares * close > room:
            fails.append(f"현금 한도 (계획 ${shares * close:,.0f} > 여유 ${room:,.0f})")
    risk_usd = shares * per
    if shares < 1 and not any(f.startswith("현금 한도") for f in fails):
        fails.append("수량 0 (손절폭 대비 계좌가 작음)")
    open_risk = sum(float(x["risk_usd"] or 0) for x in live) + sum(a["risk_usd"] for a in approved)
    if (open_risk + risk_usd) / equity * 100 > risk["max_open_risk_pct"]:
        fails.append(f"총 노출 위험 {(open_risk + risk_usd) / equity * 100:.2f}% > {risk['max_open_risk_pct']}%")
    n_live = len(live) + len(approved)
    if n_live + 1 > risk["max_positions"]:
        fails.append(f"보유 종목 수 한도 ({n_live}/{risk['max_positions']})")
    sec = row.get("sector") if isinstance(row.get("sector"), str) else None
    if sec:
        same = sum(1 for x in live if x["sector"] == sec) + sum(1 for a in approved if a.get("sector") == sec)
        if same + 1 > risk["max_per_sector"]:
            fails.append(f"섹터 쏠림 ({sec} {same}/{risk['max_per_sector']})")
    return fails, {"shares": shares, "risk_usd": round(risk_usd, 2), "notional": shares * close}


def judge_signals(b: dict, name: str, pol: dict, rows: list, rules: dict) -> list[dict]:
    """그날 판정할 티켓들을 로그 순서대로 판정하고, 통과분을 진입 대기로 넣는다. 반환: 판정 기록."""
    out, approved, pend = [], [], []
    for row in rows:
        fails, plan = judge(b, pol, row, rules, approved)
        log_ok = row["decision"] == "통과"
        ok = log_ok if pol.get("follow_log") else not fails
        rec = {"signal_date": row["signal_date"], "ticker": row["ticker"], "book": name, "decision": "통과" if ok else "거절",
               "fails": " | ".join(fails) if not pol.get("follow_log") else (row.get("fails") if isinstance(row.get("fails"), str) else ""),
               "shares_plan": plan.get("shares") if not pol.get("follow_log") else _num(row.get("shares_plan")),
               "log_decision": row["decision"], "rejudge_same": (not fails) == log_ok}
        out.append(rec)
        if ok:
            t = new_trade(row) if pol.get("follow_log") else new_trade(row, plan["shares"], plan["risk_usd"])
            pend.append(t)
            approved.append({"ticker": t["ticker"], "sector": t["sector"], "risk_usd": float(t["risk_usd"] or 0),
                             "notional": (t["plan_px"] or 0) * (t["plan_shares"] or 0)})
    b["trades"] += pend   # 판정이 끝난 뒤 한꺼번에 (게이트와 같음)
    return out


def excursions(t: dict) -> dict:
    """MAE/MFE 를 R 과 % 로. 값이 없으면 None (N/A)."""
    out = {"mae_pct": None, "mae_r": None, "mfe_pct": None, "mfe_r": None, "giveback_r": None, "giveback_pct": None, "exit_r": None}
    if not t.get("entry") or not t.get("per"):
        return out
    e, per = t["entry"], t["per"]
    if t["mae_px"] is not None:
        out["mae_pct"], out["mae_r"] = round((t["mae_px"] / e - 1) * 100, 2), round((t["mae_px"] - e) / per, 2)
    if t["mfe_px"] is not None:
        out["mfe_pct"], out["mfe_r"] = round((t["mfe_px"] / e - 1) * 100, 2), round((t["mfe_px"] - e) / per, 2)
    if t["status"] == "closed":
        out["exit_r"] = round((t["exit"] - e) / per, 2)
        if t["mfe_px"] is not None:   # MFE 대비 반납폭 = 가장 좋았던 지점에서 청산가까지 내준 폭
            out["giveback_r"] = round((t["mfe_px"] - t["exit"]) / per, 2)
            out["giveback_pct"] = round((t["mfe_px"] - t["exit"]) / e * 100, 2)
    return out
