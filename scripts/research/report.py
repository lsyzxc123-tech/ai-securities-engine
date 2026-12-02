"""연구 현황 보고서 (docs/research/연구현황.md) 만들기 — data/research/ 의 자료와 상태만 읽는다. 순수 계산."""
import json
from pathlib import Path

import pandas as pd

import engine as E

MIN_CLOSED = 20   # 청산이 이보다 적으면 결론을 내지 않는다 ("표본 부족")
MODE = {"backfill": "과거 재계산", "daily": "매일 추가", "catchup": "늦게 추가"}


def _read(p: Path) -> pd.DataFrame:
    return pd.read_csv(p) if p.exists() and p.stat().st_size > 0 else pd.DataFrame()


def f(v, n=2, sign=False, unit=""):
    if v is None or v == "" or (isinstance(v, float) and pd.isna(v)):
        return "N/A"
    return f"{float(v):{'+' if sign else ''},.{n}f}{unit}"


def rp(r, pct, sign=False):
    """'R / %' 한 칸. 값이 없으면 N/A 하나만."""
    return "N/A" if r is None else f"{f(r, 2, sign)}R / {f(pct, 2, sign, '%')}"


def table(head: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows] + [""]


def build(data: Path, state: dict, rules: dict, rules_changed: bool = False) -> str:
    daily, runs = _read(data / "books_daily.csv"), _read(data / "run_log.csv")
    stops, decisions = _read(data / "stops_cluster.csv"), _read(data / "decisions.csv")
    asof = state["last_date"]
    if asof is None or daily.empty:
        return "# 연구 현황\n\n아직 처리한 날짜가 없다.\n" + (f"\n멈춘 이유: {runs.iloc[-1]['blocked']}\n" if len(runs) else "")
    run = runs.iloc[-1]
    account = float(rules["account_usd"])
    v0d = daily[daily["book"] == "V0"]
    bad = v0d[~v0d["v0_ok"].astype(str).eq("True")]
    worst = v0d["diff_pp"].abs().max()
    last = {b: daily[daily["book"] == b].iloc[-1] for b in E.POLICIES if (daily["book"] == b).any()}
    books = state["books"]
    rej, sigs = state["rej"]["book"]["trades"], state["rej"]["signals"]
    n_dup = sum(1 for s in sigs if s["virtual"].startswith("제외"))
    n_na = sum(1 for s in sigs if s["virtual"].startswith("N/A"))
    r_closed = [t for t in rej if t["status"] == "closed"]
    r_open = [t for t in rej if t["status"] == "open"]
    v0_tr = [t for t in books["V0"]["trades"] if t["entry_date"]]
    v0_closed = [t for t in v0_tr if t["status"] == "closed"]
    n_bf = int((v0d["mode"] == "backfill").sum())
    n_dy = len(v0d) - n_bf
    corr_last = None
    cp = data / "corr_daily.jsonl"
    if cp.exists():
        lines = cp.read_text(encoding="utf-8").strip().splitlines()
        corr_last = json.loads(lines[-1]) if lines else None
    small = f"표본 부족 (청산 {{n}}건 < {MIN_CLOSED}건) — 결론 내지 않음"

    o = ["# 연구 현황 (연구용 읽기 전용 도구 4종)", "",
         f"**기준 날짜: {asof} 미국 장 마감** · 받은 시세의 마지막 날짜 {run['spy_last']} · 만든 시각 {run['run_utc']}", "",
         "자동으로 만든 문서다 (`scripts/research/run.py`). 직접 고치지 않는다. 계산 방법·대체한 부분은 `docs/research/방법.md`.",
         "게이트 판정·기준과 무관한 기록용 자료다. AI 호출 없음. 가격은 배당 조정 안 한 실제 가격.", "", "## 요약", ""]
    s2 = " · ".join(f"{b} {f(last[b]['ret_pct'], 2, True, '%')} (MDD {f(last[b]['mdd_pct'], 2, False, '%')}, 현금 최저 ${f(last[b]['cash_min_to_date'], 0)})" for b in last)
    o += [f"1. **V0 대조 ({v0d['date'].iloc[0]}~{asof}, {len(v0d)}거래일)**: " + (f"전부 통과 — 실제 장부와 최대 차이 {worst:.3f}%p (허용 {E.V0_TOL_PP}%p)" if bad.empty
          else f"❌ {len(bad)}일 초과 ({', '.join(bad['date'])}) — 그날의 다른 장부 결과는 무효"),
          f"2. **장부 비교 ({asof} 종가)**: {s2}",
          f"3. **거절 추적 ({asof}까지)**: 거절 {len(sigs)}건 = 중복 {n_dup}건(가상 진입 제외) + 가상 진입 {len(sigs) - n_dup - n_na}건 + N/A {n_na}건. "
          f"가상 진입 중 청산 {len(r_closed)}건 · 보유 {len(r_open)}건 → " + (small.format(n=len(r_closed)) if len(r_closed) < MIN_CLOSED else "아래 표 참고"),
          f"4. **동시 손절·상관 ({asof})**: 2건 이상 같은 날 손절된 날 {stops['date'].nunique() if len(stops) else 0}일. "
          + (f"보유 {corr_last['n_held']}종목 중 60일 상관 0.7 이상 {len(corr_last['high_pairs'])}쌍, 묶음 {len(corr_last['clusters'])}개"
             f" (섹터가 다른 묶음 {sum(c['cross_sector'] for c in corr_last['clusters'])}개)" if corr_last else "보유 종목 상관: N/A"),
          f"5. **MAE/MFE ({asof})**: 실제 장부 기준(V0) 거래 {len(v0_tr)}건 (청산 {len(v0_closed)}, 보유 {len(v0_tr) - len(v0_closed)}) 기록. "
          + small.format(n=len(v0_closed)) if len(v0_closed) < MIN_CLOSED else f"5. **MAE/MFE ({asof})**: 거래 {len(v0_tr)}건 기록", ""]
    if rules_changed:
        o += ["> ⚠️ 규칙 파일(firm/gate_rules.yaml·tunable.yaml)이 지난 실행 뒤 바뀌었다. 이 날짜부터의 값은 새 규칙으로 계산됐다. 그 전 날짜는 그대로 둔다.", ""]

    o += ["## 0. 자료 기준", "",
          f"- 시세 요청: `start={run['px_start']}`, `end={run['px_end_exclusive']}` (yfinance 의 end 는 포함되지 않음 → 실제로는 그 전날까지), `auto_adjust=False`",
          f"- 받은 시세: SPY {run['spy_first']} ~ {run['spy_last']} · 못 받은 종목: {run['lost'] if isinstance(run['lost'], str) and run['lost'] else '없음'}"
          f" · 확정 전이라 뺀 오늘 일봉 {run['cut_unsettled']}종목",
          f"- 과거 재계산(backfill): {v0d['date'].iloc[0]} ~ {state['backfill_end']} ({n_bf}거래일, 처음 실행 때 한꺼번에 계산) · 매일 추가: {n_dy}거래일",
          "- 표의 '구분' 칸: 과거 재계산 = 지나간 날을 나중에 계산한 값, 매일 추가 = 그날 장 마감 뒤 계산해 고정한 값",
          (f"- ⚠️ 이번 실행이 멈춘 곳: {run['blocked']}" if isinstance(run["blocked"], str) and run["blocked"] else "- 이번 실행: 멈춤 없음"), ""]

    o += ["## 1. V0 대조 (현재 규칙 장부 ↔ 실제 장부)", "",
          f"V0 는 실제 장부와 같은 신호·같은 규칙을 실제 가격으로 따라간 장부다. 자산 차이가 {E.V0_TOL_PP}%p(시작 자산 대비)를 넘는 날은 다른 장부(V1~V3) 결과를 무효로 본다.", ""]
    o += table(["날짜", "실제 장부 자산", "V0 자산", "차이(%p)", "판정", "구분"],
               [[r["date"], f(r["ledger_equity"]), f(r["equity"]), f(r["diff_pp"], 3, True),
                 "✅ 통과" if str(r["v0_ok"]) == "True" else "❌ 무효", MODE.get(r["mode"], r["mode"])] for _, r in v0d.iterrows()])
    v0dec = decisions[decisions["book"] == "V0"] if len(decisions) else decisions
    if len(v0dec):
        miss = v0dec[~v0dec["rejudge_same"].astype(str).eq("True")]
        o += [f"- 판정 재현 검사: 엔진이 V0 상태로 다시 판정한 결과가 게이트 로그와 같은 티켓 {len(v0dec) - len(miss)}/{len(v0dec)}건"
              + (f" · 다른 티켓: {', '.join(miss['signal_date'].astype(str) + ' ' + miss['ticker'])} — 대안 장부의 재판정을 읽을 때 주의" if len(miss) else ""),
              "- 실제 장부는 배당 조정가로 평가하고 과거 줄을 매일 다시 쓴다. 위 '실제 장부 자산'은 그 날짜를 처리한 시점에 읽은 값이다", ""]

    o += ["## 2. 대안 규칙 그림자 장부", ""]
    o += table(["장부", "규칙", f"자산 ({asof})", "수익률", "MDD", "현금 (종가)", "현금 최저", "보유", "매수 금액", "청산", "V0 대조"],
               [[b, E.POLICIES[b]["label"], f(r["equity"]), f(r["ret_pct"], 2, True, "%"), f(r["mdd_pct"], 2, False, "%"), f(r["cash_close"], 0),
                 f(r["cash_min_to_date"], 0), int(r["n_open"]), f(r["invested"], 0), sum(1 for t in books[b]["trades"] if t["status"] == "closed"),
                 "유효" if bad.empty else f"무효일 {len(bad)}일"] for b, r in last.items()])
    o += ["- 현금 = 시작 자산 + 확정 손익 − 보유 종목 매수 금액. 현금 최저 = 매일 '시가 진입 직후'와 '종가' 중 가장 낮았던 값",
          "- " + small.format(n=len(v0_closed)) + " (장부 간 우열을 정하지 않는다)" if len(v0_closed) < MIN_CLOSED else "", "",
          "### 자산 곡선 (날짜별)", ""]
    piv = daily.pivot(index="date", columns="book", values="equity")
    md = dict(zip(v0d["date"], v0d["mode"]))
    o += table(["날짜"] + list(piv.columns) + ["구분"], [[d] + [f(piv.loc[d, b]) for b in piv.columns] + [MODE.get(md.get(d), "")] for d in piv.index])
    o += ["### 청산 내역", ""]
    cl = [[b, t["ticker"], t["entry_date"], f(t["entry"]), int(t["shares"]), t["exit_date"], f(t["exit"]), t["reason"], f(t["pnl"], 2, True), f(t["r"], 2, True)]
          for b in E.POLICIES for t in books[b]["trades"] if t["status"] == "closed"]
    o += table(["장부", "종목", "진입일", "매수가", "주식 수", "청산일", "청산가", "사유", "손익($)", "R"], cl) if cl else ["청산 없음", ""]
    o += ["### 장부 간 차이 분해 (V0 대비, 거래별)", "",
          f"자산 차이 = 거래별 손익 차이의 합. 손익은 {asof} 종가 기준 (청산 = 확정, 보유 = 평가).", ""]
    base = {t["id"]: t for t in books["V0"]["trades"]}
    for b in [x for x in E.POLICIES if x != "V0"]:
        mine = {t["id"]: t for t in books[b]["trades"]}
        rows, tot = [], 0.0
        for i in sorted(set(base) | set(mine)):
            a, c = base.get(i), mine.get(i)
            pa, pc = (E.pnl_of(a) if a else 0.0), (E.pnl_of(c) if c else 0.0)
            sa, sc = (a["shares"] if a and a["entry_date"] else 0), (c["shares"] if c and c["entry_date"] else 0)
            if abs(pc - pa) < 0.005 and sa == sc:
                continue
            tot += pc - pa
            why = ("V0 에만 진입" + (f" ({c['reason']})" if c and c["reason"] else " (거절)") if sc == 0 and sa else
                   "이 장부에만 진입" if sa == 0 and sc else f"수량 {sa} → {sc}" if sa != sc else "같은 수량, 청산 다름")
            if (a and a["status"] == "pending") or (c and c["status"] == "pending"):
                why += " · 진입 대기"
            rows.append([i, sa, sc, f(pa, 2, True), f(pc, 2, True), f(pc - pa, 2, True), why])
        gap = (float(last[b]["equity"]) - float(last["V0"]["equity"])) if b in last else None
        o += [f"**{b} − V0: 자산 차이 {f(gap, 2, True)}달러** (거래별 차이 합 {f(tot, 2, True)})", ""]
        o += table(["거래", "V0 주식 수", f"{b} 주식 수", "V0 손익", f"{b} 손익", "차이", "원인"], rows) if rows else ["차이 나는 거래 없음", ""]
    if len(decisions):
        ch = decisions[(decisions["book"] != "V0") & (decisions["decision"] != decisions["log_decision"])]
        o += ["### 판정이 실제와 달라진 티켓", ""]
        o += table(["신호일", "종목", "장부", "실제 판정", "이 장부 판정", "사유"],
                   [[r["signal_date"], r["ticker"], r["book"], r["log_decision"], r["decision"], r["fails"].replace(" | ", " · ") if isinstance(r["fails"], str) else ""]
                    for _, r in ch.iterrows()]) if len(ch) else ["없음", ""]

    o += ["## 3. 거절 종목 추적", "",
          "게이트 로그의 거절 신호를 '다음 거래일 시가 진입'으로 가상 진입시킨 기록이다. 손절·목표·수량은 통과했을 때와 같은 규칙. 중복 거절은 가상 진입에서 뺀다.",
          "한 신호에 사유가 여러 개면 사유마다 한 번씩 센다 (사유별 합계는 신호 수보다 많다).", ""]
    cats = {}
    for s in sigs:
        for c in s["cats"]:
            cats.setdefault(c, []).append(s["id"])
    vt = {t["id"]: t for t in rej}
    rows = []
    for c, ids in sorted(cats.items(), key=lambda kv: -len(kv[1])):
        ts = [vt[i] for i in ids if i in vt and vt[i]["entry_date"]]
        done = [t for t in ts if t["status"] == "closed"]
        opn = [t for t in ts if t["status"] == "open"]
        loss = sum(t["pnl"] for t in done if t["pnl"] < 0)
        gain = sum(t["pnl"] for t in done if t["pnl"] > 0)
        rows.append([c, len(ids), len(ts), len(done), f(-loss, 0), f(gain, 0), f(gain + loss, 0, True), len(opn), f(sum(E.pnl_of(t) for t in opn), 0, True),
                     "표본 부족" if len(done) < MIN_CLOSED else ("거절이 이득" if gain + loss < 0 else "거절이 손해")])
    o += table(["거절 사유", "신호 수", "가상 진입", "청산", "막은 손실($)", "놓친 수익($)", "순효과: 놓친 손익($)", "보유 중", "보유 평가손익($)", "판단"], rows)
    o += ["- 막은 손실 = 가상 진입했다면 났을 손실 합계 (거절 덕에 피함). 놓친 수익 = 가상 진입했다면 났을 이익 합계. 청산된 건만 센다", "",
          f"### 거절 신호 목록 ({asof} 종가 기준)", ""]
    rows = []
    for s in sigs:
        t = vt.get(s["id"])
        x = E.excursions(t) if t else {}
        rows.append([s["signal_date"], s["ticker"], " · ".join(s["cats"]), s["virtual"],
                     (t["entry_date"] or "대기") if t else "–", f(t["entry"]) if t and t["entry"] else "–", int(t["shares"]) if t and t["entry_date"] else "–",
                     ({"open": "보유", "closed": f"{t['exit_date']} {t['reason']}", "cancelled": t["reason"], "pending": "진입 대기"}[t["status"]]) if t else "–",
                     f(E.pnl_of(t), 2, True) if t and t["entry_date"] else "–",
                     f(E.pnl_of(t) / t["risk_usd"], 2, True) if t and t["entry_date"] and t["risk_usd"] else "–",
                     f(x.get("mae_r"), 2, True) if t else "–", f(x.get("mfe_r"), 2, True) if t else "–", MODE.get(s["mode"], s["mode"])])
    o += table(["신호일", "종목", "거절 사유", "가상 진입", "진입일", "매수가", "주식 수", "상태", "손익($)", "R", "MAE(R)", "MFE(R)", "구분"], rows) if rows else ["거절 신호 없음", ""]

    o += ["## 4. 동시 손절·상관 분석", "", "### 같은 날 2건 이상 손절된 날", ""]
    if len(stops):
        for d, g in stops.groupby("date"):
            r0 = g.iloc[0]
            o += [f"**{d}** — {len(g)}건 손절 · 그날 SPY {f(r0['spy_ret_pct'], 2, True, '%')} · 상관 계산 구간 {r0['window'] if isinstance(r0['window'], str) else 'N/A'} (직전 60거래일)"
                  f" · {MODE.get(r0['mode'], r0['mode'])}", ""]
            o += table(["종목", "섹터", "그날 등락", "섹터 ETF", "ETF 등락", "SPY 베타(60일)", "손익($)"],
                       [[r["ticker"], r["sector"], f(r["ret_pct"], 2, True, "%"), r["etf"] if isinstance(r["etf"], str) else "N/A", f(r["etf_ret_pct"], 2, True, "%"),
                         f(r["beta"]), f(r["pnl_usd"], 2, True)] for _, r in g.iterrows()])
            o += [f"- 종목 간 60일 수익률 상관: {r0['pairs'] if isinstance(r0['pairs'], str) and r0['pairs'] else 'N/A'}",
                  f"- 섹터별 건수: {r0['sector_counts']} → 섹터 한도({int(rules['risk']['max_per_sector'])}개) 판정: **{r0['sector_limit_verdict']}**", ""]
    else:
        o += ["없음", ""]
    o += [f"### 현재 보유 종목의 60일 상관 ({asof})", ""]
    if corr_last and corr_last["matrix"]:
        tk = list(corr_last["matrix"])
        o += [f"계산 구간 {corr_last['window']} · 60일치가 없어 뺀 종목(N/A): {', '.join(corr_last['na']) or '없음'}", ""]
        o += table([""] + tk, [[a] + [("–" if a == b else (f"**{corr_last['matrix'][a][b]:.2f}**" if corr_last["matrix"][a][b] >= 0.7 else f"{corr_last['matrix'][a][b]:.2f}")) for b in tk] for a in tk])
        o += ["상관 0.7 이상인 쌍: " + (", ".join(f"{p['a']}–{p['b']} {p['corr']:.2f}{' (섹터 다름)' if p['cross_sector'] else ''}" for p in corr_last["high_pairs"]) or "없음"), ""]
        for c in corr_last["clusters"]:
            o.append(f"- 묶음: {', '.join(c['tickers'])} ({' / '.join(c['sectors'])}) → {c['sector_limit_verdict']}")
        o += ["" if corr_last["clusters"] else "- 묶음 없음", ""]
    else:
        o += ["N/A (보유 종목 없음 또는 60거래일치 시세 없음)", ""]

    o += ["## 5. MAE/MFE (진입 후 최대 역행·최대 순행)", "",
          "일봉 저가·고가 기준. R = (가격 − 매수가) ÷ (매수가 − 손절가). 반납폭 = MFE 에서 청산가까지 내준 폭. 실제 장부 기준(V0) 거래.",
          "청산일에는 청산 뒤 가격을 넣지 않는다 (손절일의 고가, 익절일의 저가 제외). 같은 날 손절·목표가 모두 닿으면 '순서 불명'.", ""]
    rows = []
    for t in v0_tr:
        x = E.excursions(t)
        rows.append([t["ticker"] + (" ⚓" if t["anchor"] else ""), t["entry_date"], "보유" if t["status"] == "open" else f"{t['exit_date']} {t['reason']}",
                     rp(x["mae_r"], x["mae_pct"], True), t["mae_date"] or "N/A", rp(x["mfe_r"], x["mfe_pct"], True), t["mfe_date"] or "N/A",
                     f(x["exit_r"], 2, True) if t["status"] == "closed" else f(E.pnl_of(t) / t["risk_usd"] if t["risk_usd"] else None, 2, True) + " (평가)",
                     rp(x["giveback_r"], x["giveback_pct"]) if t["status"] == "closed" else "–",
                     f"순서 불명 ({t['both_hit']})" if t["both_hit"] else ""])
    o += table(["종목", "진입일", "상태", "MAE", "MAE 날짜", "MFE", "MFE 날짜", "결과 R", "MFE 대비 반납폭", "비고"], rows) if rows else ["거래 없음", ""]
    o += ["- MFE 가 N/A 인 건: 진입한 날 바로 손절돼 손절 전 고가를 알 수 없는 거래 (추정하지 않음)",
          "- ⚓ = 11-05 진입 4건. 장부에 기록된 매수가(전날 시가, 알려진 운영 오류)를 그대로 썼다. 실제 시가와 달라 MAE/MFE 를 다른 거래와 나란히 비교하면 안 된다",
          "- " + (small.format(n=len(v0_closed)) if len(v0_closed) < MIN_CLOSED else f"청산 {len(v0_closed)}건"), "",
          "## 6. 확인할 수 없어 N/A 인 항목·대체한 부분", "",
          "- 알려진 매수가 오류 거래(data/known_entry_errors.json)의 매수가: 실제 시가로 재현 불가 (장부에 전날 시가가 기록됨) → 장부 값 사용, ⚓ 표시",
          "- 대안 장부(V1~V3)의 재판정: 실적일·변동성 등 장부 상태와 무관한 사유는 게이트 로그 값을 그대로 썼다 (당시 시세·실적일을 다시 받을 수 없음)",
          "- 현금 한도(V1·V3): 게이트에 아직 없는 규칙이라 제안 문서 2-1 을 따라 구현했다. V3 의 종목당 12%는 지금처럼 수량 축소, 현금 초과만 거절",
          "- 장중 순서: 일봉만 있어 같은 날 손절·목표 동시 도달은 '순서 불명'(게이트 규칙대로 손절 처리)",
          f"- 가상 진입 N/A (시세·계획 값 없음): {n_na}건 · 60일 상관에서 빠진 보유 종목: {', '.join(corr_last['na']) if corr_last and corr_last['na'] else '없음'}", "",
          "## 7. 실행 기록 (최근 10회)", ""]
    o += table(["실행 시각(UTC)", "시세 start", "시세 end(미포함)", "받은 마지막 날짜", "처리한 날짜", "멈춤", "걸린 시간(초)"],
               [[r["run_utc"], r["px_start"], r["px_end_exclusive"], r["spy_last"],
                 (f"{r['first_day']}~{r['last_day']} ({int(r['days'])}일)" if isinstance(r["first_day"], str) and r["first_day"] else "없음"),
                 r["blocked"] if isinstance(r["blocked"], str) else "", r["seconds"]] for _, r in runs.tail(10).iterrows()])
    return "\n".join(x for x in o if x is not None)
