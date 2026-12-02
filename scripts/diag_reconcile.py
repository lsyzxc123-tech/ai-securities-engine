"""진단: 섀도 장부를 원본 시세로 처음부터 다시 계산해 대조한다 (읽기 전용, AI 호출 없음, 비용 $0).

기준: docs/게이트_2주점검_기준.md 1-1 '장부 숫자가 원본과 다름' + 보완 5 (2026-11-10 사용자 결정)
  매수가·청산가·평가를 모두 원본 시세로 재계산해서 자산 차이가 0.1%p 이내여야 통과.

재계산 방법 (게이트 규칙 그대로, 장 마감 후 확정 일봉 기준)
  - 진입: 신호 다음 거래일 원본 시가 (비용 적용일 이후는 비용 포함), 손절 = 시가 − stop_atr × ATR(신호일까지)
  - 수량: 비용 적용일(costs.start_date) 전 진입은 시작 자산 기준, 그 뒤는 진입 전날 재계산 자산 기준 (보완 4)
  - 청산: 원본 저가·고가로 손절·익절, 보유기간 만료는 종가
  - 평가: 원본 종가
  - 가격: 야후 일봉, 배당 조정을 하지 않은 실제 거래 가격 (auto_adjust=False, 액면분할만 반영)
  --base=날짜 를 주면 그날 종가까지의 장부(보유 종목의 주식 수·손절가·익절가, 이미 끝난 거래)는 그대로 넘겨받고
  그 뒤의 진입·청산·평가만 재계산해, 그날 종가 대비 수익률로 비교한다 (재점검: --base=2026-11-10).

사용법: python scripts/diag_reconcile.py [--base=2026-11-10] [날짜 ...]   (날짜 없으면 장부의 모든 날)
"""
import math
import os
import sys
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import gate as G  # noqa: E402

TOL_PP = 0.1


def replay(book: pd.DataFrame, px: dict, rules: dict, holding: int, base: str | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(날짜별 재계산 자산, 재계산한 거래 목록). 장부는 건드리지 않는다."""
    risk, acct = rules["risk"], float(rules["account_usd"])
    cost_start = (rules.get("costs") or {}).get("start_date")
    base_ts = pd.Timestamp(base) if base else None
    T = []
    for _, r in book.iterrows():
        if pd.isna(r["signal_date"]) or px.get(r["ticker"]) is None:
            continue
        t = {"id": r["id"], "ticker": r["ticker"], "signal": pd.Timestamp(r["signal_date"]), "kept": False,
             "scale": float(r["risk_scale"]) if pd.notna(r["risk_scale"]) else 1.0,
             "entry_date": None, "entry": None, "stop": None, "target": None, "shares": 0, "exit_date": None, "exit": None,
             "reason": None, "pnl": 0.0}
        if base_ts is not None and pd.notna(r["entry_date"]) and pd.Timestamp(r["entry_date"]) <= base_ts:
            t.update(kept=True, entry_date=pd.Timestamp(r["entry_date"]), entry=float(r["entry"]), stop=float(r["stop"]),
                     target=float(r["target"]), shares=float(r["shares"]))
            if pd.notna(r["exit_date"]) and pd.Timestamp(r["exit_date"]) <= base_ts:
                t.update(exit_date=pd.Timestamp(r["exit_date"]), exit=float(r["exit"]), reason=r["exit_reason"], pnl=float(r["pnl_usd"]))
        elif base_ts is not None and t["signal"] < base_ts and pd.isna(r["entry_date"]):
            continue   # 기준일 전에 진입 없이 끝난 티켓 (수량 0 등)
        T.append(t)
    idx = px[G.BENCH].index
    first = min([t["entry_date"] for t in T if t["entry_date"] is not None] + [t["signal"] for t in T]) if T else idx[-1]
    rows, prev_eq = [], acct
    for day in idx[idx >= first]:
        for t in T:
            df = px[t["ticker"]]
            if day not in df.index:
                continue
            bar = df.loc[day]
            if t["entry_date"] is None and not t["exit_date"]:
                after = df[df.index > t["signal"]]
                if after.empty or after.index[0] != day:
                    continue
                o = float(bar["Open"])
                fill = o * (1 + G.slip_on(rules, day))
                stop = o - risk["stop_atr"] * G.atr(df[df.index <= t["signal"]])
                per = fill - stop
                eq_base = acct if (cost_start and day < pd.Timestamp(str(cost_start))) else prev_eq
                sh = math.floor(min(eq_base * risk["risk_per_trade_pct"] * t["scale"] / 100 / per,
                                    eq_base * risk["max_position_pct"] / 100 / fill)) if per > 0 else 0
                if sh < 1:
                    t.update(exit_date=day, reason="수량 0 (진입 취소)")
                    continue
                t.update(entry_date=day, entry=fill, stop=stop, target=fill + risk["reward_risk"] * per, shares=sh)
            if t["entry_date"] is None or t["exit_date"] is not None or day < t["entry_date"]:
                continue
            if t["kept"] and base_ts is not None and day <= base_ts:
                continue   # 기준일까지는 장부 그대로
            k = int(((df.index >= t["entry_date"]) & (df.index <= day)).sum()) - 1
            ex = reason = None
            if bar["Low"] <= t["stop"]:
                ex, reason = (min(t["stop"], float(bar["Open"])) if k > 0 else t["stop"]), "손절"
            elif bar["High"] >= t["target"]:
                ex, reason = (max(t["target"], float(bar["Open"])) if k > 0 else t["target"]), "익절"
            elif k + 1 >= holding:
                ex, reason = float(bar["Close"]), "보유기간 만료"
            if ex is not None:
                ex *= 1 - G.slip_on(rules, day)
                t.update(exit_date=day, exit=ex, reason=reason, pnl=(ex - t["entry"]) * t["shares"])
        eq = acct
        for t in T:
            if t["entry_date"] is None or day < t["entry_date"]:
                continue
            if t["exit_date"] is not None and day >= t["exit_date"]:
                eq += t["pnl"]
            elif day in px[t["ticker"]].index:
                eq += (float(px[t["ticker"]].loc[day, "Close"]) - t["entry"]) * t["shares"]
        rows.append({"date": day.strftime("%Y-%m-%d"), "equity": round(eq, 2)})
        prev_eq = eq
    return pd.DataFrame(rows), pd.DataFrame(T)


def px_report(px: dict, want: list[str]) -> list[str]:
    """받은 일봉의 범위 (2026-11-12 추가, 사용자 승인): 요청 값, 종목별 첫 날짜·마지막 날짜, 마지막 날짜가 뒤처진 종목."""
    out = ["### 받은 일봉 범위", "",
           "- 요청: `period=15mo`, `start` 없음, `end` 없음, `auto_adjust=False` (scripts/gate.py `download` — 일일 업무와 같은 함수, 조정 여부만 다름)",
           f"- 실행 시각: {pd.Timestamp.now('UTC'):%Y-%m-%d %H:%M} UTC = {pd.Timestamp.now('America/New_York'):%Y-%m-%d %H:%M} 미국 동부"]
    last = {t: px[t].index[-1] for t in px}
    if not last:
        return out + ["- 받은 시세 없음"]
    newest = max(last.values())
    b = px.get(G.BENCH)
    out.append(f"- {G.BENCH}: {b.index[0]:%Y-%m-%d} ~ {b.index[-1]:%Y-%m-%d} ({len(b)}일)" if b is not None else f"- {G.BENCH}: 없음")
    out.append(f"- 종목 {len(want)}개 중 받은 것 {sum(t in px for t in want)}개, 첫 날짜 {min(px[t].index[0] for t in px):%Y-%m-%d} ~ 마지막 날짜 {newest:%Y-%m-%d}")
    behind = {t: d for t, d in last.items() if d < newest}
    out.append("- 마지막 날짜가 뒤처진 종목: " + (", ".join(f"{t} {d:%m-%d}" for t, d in sorted(behind.items())) if behind else "없음"))
    return out


def raw_tail(tickers: list[str]) -> list[str]:
    """빈 칸을 버리기 전의 마지막 3일 원자료 (조정 안 함 vs 조정). 최신 일봉이 빈 칸 때문에 버려지는지 확인용."""
    import yfinance as yf
    out = ["", "### 마지막 3일 원자료 (빈 칸 버리기 전)", ""]
    for adj in (False, True):
        try:
            px = yf.download(tickers, period="15mo", auto_adjust=adj, progress=False, group_by="column")
        except Exception as ex:
            out.append(f"- auto_adjust={adj}: 받기 실패 ({type(ex).__name__})")
            continue
        out.append(f"- auto_adjust={adj}: 표의 날짜 {px.index[0]:%Y-%m-%d} ~ {px.index[-1]:%Y-%m-%d}")
        for t in tickers:
            for day in px.index[-3:]:
                try:
                    v = {f: px[f][t].loc[day] for f in ["Open", "High", "Low", "Close", "Volume"]}
                except KeyError:
                    out.append(f"  - {t} {day:%m-%d}: 칸 없음")
                    continue
                nan = [f for f, x in v.items() if pd.isna(x)]
                out.append(f"  - {t} {day:%m-%d}: 종가 {v['Close']:.2f}" + (f" · 빈 칸: {', '.join(nan)} → 이 날은 버려짐" if nan else " · 빈 칸 없음"))
    for label, fn in (("한 종목씩 받기 (download)", lambda: yf.download([G.BENCH], period="5d", auto_adjust=False, progress=False, group_by="column")),
                      ("한 종목씩 받기 (history)", lambda: yf.Ticker(G.BENCH).history(period="5d", auto_adjust=False))):
        try:
            d = fn()
            c = d["Close"]
            c = c[G.BENCH] if hasattr(c, "columns") else c
            out.append(f"- {G.BENCH} {label}: " + ", ".join(f"{pd.Timestamp(k):%m-%d} {'빈 칸' if pd.isna(v) else format(float(v), '.2f')}" for k, v in c.tail(3).items()))
        except Exception as ex:
            out.append(f"- {G.BENCH} {label}: 실패 ({type(ex).__name__})")
    return out


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    base = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--base=")), None)
    rules = yaml.safe_load(G.RULES.read_text(encoding="utf-8"))
    holding = int(yaml.safe_load(G.TUNABLE.read_text(encoding="utf-8"))["holding_days"])
    acct = float(rules["account_usd"])
    book = G.load_book()
    led = pd.read_csv(G.EQUITY)
    led_eq = dict(zip(led["date"].astype(str), led["equity"].astype(float)))
    want = sorted(set(book["ticker"].dropna()))
    # 가격 기준 (보완 5의 3-1): 야후 일봉, 배당 조정을 하지 않은 실제 거래 가격(액면분할만 반영), 장 마감 후 확정 값
    px = G.download(want, auto_adjust=False)
    lost = [t for t in want if t not in px]
    got = px_report(px, want)
    px, cut = G.drop_unsettled(px)
    got.append(f"- 확정 전이라 뺀 오늘 일봉: {len(cut)}종목" + (f" (남은 마지막 날짜 {px[G.BENCH].index[-1]:%Y-%m-%d})" if cut and G.BENCH in px else ""))
    got += raw_tail([G.BENCH] + want[-2:])
    calc, trades = replay(book, px, rules, holding, base)
    calc_eq = dict(zip(calc["date"], calc["equity"]))
    days = args or [d for d in led_eq if not base or d > base]
    denom = led_eq.get(base, acct) if base else acct
    out = ["## 섀도 장부 ↔ 원본 시세 대조 (매수가·청산가·평가 모두 재계산)", "",
           f"기준: {'시작 자산 $' + format(acct, ',.0f') + ' (전 기간)' if not base else base + ' 종가 장부 자산 $' + format(denom, ',.2f') + ' (그 뒤만 재계산)'}"
           f" · 허용 오차 {TOL_PP}%p", "",
           "| 날짜 | 장부 자산 | 재계산 자산 | 장부 수익률 | 재계산 수익률 | 차이(%p) | 판정 |", "|---|---|---|---|---|---|---|"]
    bad = waiting = 0
    if lost:
        out.insert(2, f"**⚠️ 시세를 받지 못한 종목: {', '.join(lost)} — 아래 숫자는 이 종목이 빠져 있어 믿을 수 없음**")
        bad += 1
    for d in days:
        a, b = led_eq.get(d), calc_eq.get(d)
        if a is not None and b is None and G.BENCH in px and pd.Timestamp(d) > px[G.BENCH].index[-1]:
            # 원본 시세가 그날 일봉을 아직 안 줌(빈 칸) — 장부가 틀렸다는 뜻이 아니라 비교를 못 한 것 (2026-11-12 추가)
            out.append(f"| {d} | {a:,.2f} | (원본 시세 아직 없음) | – | – | – | ⏳ 대조 못 함 |")
            waiting += 1
            continue
        if a is None or b is None:
            out.append(f"| {d} | {'(줄 없음)' if a is None else format(a, ',.2f')} | {'(시세 없음)' if b is None else format(b, ',.2f')} | – | – | – | ❌ |")
            bad += 1
            continue
        diff = (a - b) / denom * 100
        ok = abs(diff) <= TOL_PP
        bad += not ok
        out.append(f"| {d} | {a:,.2f} | {b:,.2f} | {(a / denom - 1) * 100:+.2f}% | {(b / denom - 1) * 100:+.2f}% | {diff:+.3f} | {'✅ 통과' if ok else '❌ 초과'} |")

    out += ["", "### 거래별 대조 (장부 → 재계산)", "", "| 종목 | 진입일 | 매수가 | 손절가 | 주식 수 | 청산 |", "|---|---|---|---|---|---|"]
    f = lambda v, n=2: "–" if v is None or pd.isna(v) else f"{float(v):,.{n}f}"
    for _, t in trades.iterrows():
        r = book[book["id"] == t["id"]].iloc[0]
        ed = t["entry_date"].strftime("%m-%d") if pd.notna(t["entry_date"]) else "–"
        lx = f"{str(r['exit_date'])[5:]} {r['exit_reason']} {f(r['exit'])}" if pd.notna(r["exit_date"]) else ("보유" if pd.notna(r["entry_date"]) else str(r["status"]))
        cx = f"{t['exit_date'].strftime('%m-%d')} {t['reason']} {f(t['exit'])}" if pd.notna(t["exit_date"]) else ("보유" if pd.notna(t["entry_date"]) else "대기")
        late = G.BENCH in px and pd.notna(r["entry_date"]) and pd.Timestamp(r["entry_date"]) > px[G.BENCH].index[-1]
        same = t["kept"] or (pd.isna(r["entry_date"]) and pd.isna(t["entry_date"])) or (f(r["entry"]) == f(t["entry"]) and f(r["shares"], 0) == f(t["shares"], 0) and lx == cx)
        out.append(f"| {t['ticker']}{' (넘겨받음)' if t['kept'] else ''} | {str(r['entry_date'])[5:] if pd.notna(r['entry_date']) else '–'} → {ed} | "
                   f"{f(r['entry'])} → {f(t['entry'])} | {f(r['stop'])} → {f(t['stop'])} | {f(r['shares'], 0)} → {f(t['shares'] or None, 0)} | {lx} → {cx} {'' if same else ('⏳ 원본 시세 아직 없음' if late else '❌')} |")
    res = "전부 통과" if bad == 0 and waiting == 0 else " · ".join(
        ([f"자산 차이 초과 {bad}일"] if bad else []) + ([f"대조 못 한 날 {waiting}일 (원본 시세가 아직 빈 칸 — 나중에 다시 실행)"] if waiting else []))
    out += ["", f"**결과: {res}** (원본 = 야후 일봉·배당 조정 안 한 실제 거래 가격, 받은 시각 기준)"]
    out += [""] + got
    text = "\n".join(out)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 0   # 진단이라 불일치가 있어도 실행은 성공으로 끝낸다 (결과는 표로 확인)


if __name__ == "__main__":
    sys.exit(main())
