"""매일 프로그램 점검 (AI 없음) — 이상이 있을 때만 점검관 AI 를 부른다.

확인 항목 (기준값은 ops/autoloop.json 의 rules — 보호 파일, 사용자 승인으로만 변경)
  A 실패 실행   정기 작업 실패·시간 초과·시작 실패, 재실행에 가려진 앞선 시도 실패, 실패 단계
  B 숨은 실패   로그 속 심각 표시(rules.severe_markers), 흔한 표시(rules.noise_markers)는 최근 7일 평균의 noise_factor 배 초과일 때만
  C 결과 누락   일일 업무 장부가 26시간 넘게 갱신 안 됨, 최근 애널리스트 결과 파일이 빔, 부서 신호 멈춤
  D 비용 급증   최근 24시간 API 비용이 앞선 7일 하루 중간값의 cost_spike_factor 배 초과 (그리고 cost_spike_min_usd 이상),
                하루 호출 상한 도달, 출력 상한까지 쓴 답변
  E 성적 이상   섀도 하루 수익 − SPY ≤ shadow_day_vs_spy_pp, 고점 대비 ≤ shadow_dd_pct, 낙폭 비율 ≥ mdd_ratio_warn,
                티켓 0건 zero_ticket_days 일 연속, 킬스위치 발동
  F 점검 누락   직전 점검일의 매일 점검 메시지가 daily_report_deadline_kst(10:30)까지 안 나감
사용법: python3 scripts/autoloop/rules_check.py <collect json> <결과 json>
결과: {"anomalies": [{"kind","title","detail"}], "checked": [...]}  — 상태 파일의 daily_check 도 갱신
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoloop import common as C  # noqa: E402

DEFAULT_RULES = {
    "severe_markers": ["Traceback", "JSONDecodeError", "KeyError", "잘림", "저장하지 않음", "변환 실패", "받기 실패",
                       "실패 코드로", "가져오지 못함"],
    "noise_markers": ["생략"], "noise_factor": 2.0,
    "ledger_stale_hours": 26, "stale_business_days": 3,
    "cost_spike_factor": 2.0, "cost_spike_min_usd": 0.10,
    "shadow_day_vs_spy_pp": -2.0, "shadow_dd_pct": -4.0, "mdd_ratio_warn": 2.0, "mdd_spy_floor_pct": 2.0,
    "zero_ticket_days": 2, "daily_report_deadline_kst": "10:30", "check_weekdays_kst": [2, 3, 4, 5, 6],
}
FAIL = {"failure", "timed_out", "startup_failure"}


def rules(st: dict) -> dict:
    return {**DEFAULT_RULES, **(st.get("rules") or {})}


def prev_check_day(today: datetime, days: list[int]) -> str:
    d = today.date() - timedelta(days=1)
    while d.isoweekday() not in days:
        d -= timedelta(days=1)
    return d.isoformat()


def check_runs(data: dict, R: dict, out: list) -> None:
    from weekly_summary import is_ops
    for r in data.get("runs", []):
        if not is_ops(r["repo"], r):
            continue
        tag = f"{r['repo']} '{r['name']}' ({r['created_at'][:16].replace('T', ' ')} UTC)"
        if r["conclusion"] in FAIL:
            out.append({"kind": "실패 실행", "title": tag, "detail": f"결과 {r['conclusion']}, 실패 단계: {', '.join(r['failed_steps']) or '-'}"})
        elif any(e in FAIL for e in r.get("earlier", [])):
            out.append({"kind": "실패 실행", "title": tag, "detail": f"재실행으로 성공했지만 앞선 시도 실패: {r['earlier']}"})
        sev = [m for m in r.get("marks", []) if any(k in m for k in R["severe_markers"])]
        if sev and r["conclusion"] not in FAIL:
            out.append({"kind": "숨은 실패", "title": tag, "detail": " / ".join(sev[:5])[:600]})
    for repo in data.get("unreadable", []):
        out.append({"kind": "실패 실행", "title": f"{repo} 실행 기록 못 읽음", "detail": "토큰 권한·GitHub 오류 확인 필요"})


def check_noise(data: dict, R: dict, st: dict, today: str, out: list) -> None:
    n = sum(1 for r in data.get("runs", []) for m in r.get("marks", []) if any(k in m for k in R["noise_markers"]))
    hist = st["daily_check"].setdefault("noise_history", {})
    prev = [v for d, v in sorted(hist.items()) if d < today][-7:]
    hist[today] = n
    for d in sorted(hist)[:-14]:
        hist.pop(d)
    if len(prev) >= 3:
        avg = sum(prev) / len(prev)
        if n > max(1.0, avg) * float(R["noise_factor"]):
            out.append({"kind": "숨은 실패", "title": f"'{'/'.join(R['noise_markers'])}' 표시 급증",
                        "detail": f"오늘 {n}줄, 최근 {len(prev)}일 평균 {avg:.1f}줄"})


def check_outputs(R: dict, out: list) -> None:
    st_p = Path("ledger/gate_state.json")
    if st_p.exists():
        g = json.loads(st_p.read_text(encoding="utf-8"))
        upd = datetime.fromisoformat(str(g.get("updated_utc")).replace("Z", "+00:00"))
        age = (C.now_utc() - upd).total_seconds() / 3600
        if age > float(R["ledger_stale_hours"]) and C.now_utc().astimezone(C.ET).isoweekday() in (2, 3, 4, 5, 6):
            out.append({"kind": "결과 누락", "title": "일일 업무 장부 갱신 안 됨",
                        "detail": f"ledger/gate_state.json 마지막 갱신 {age:.0f}시간 전"})
    agents = sorted(Path("desk/agents").glob("20*.csv"))
    if agents:
        f = agents[-1]
        if len(pd.read_csv(f)) == 0:
            out.append({"kind": "결과 누락", "title": f"애널리스트 결과 비어 있음 ({f.name})", "detail": "모든 애널리스트가 0종목 — 실패를 삼켰는지 확인"})
    try:
        import dashboard as D
        perf = D.performance()
        for r in perf.get("depts", []) if isinstance(perf, dict) else []:
            if r.get("is_stale") and (r.get("weight") or 0) > 0:
                out.append({"kind": "결과 누락", "title": f"{r['label']} 신호 멈춤", "detail": f"마지막 신호 {r['last_date']}, {r['stale_days']}거래일 전"})
    except Exception as e:
        out.append({"kind": "결과 누락", "title": "부서 신호 확인 못 함", "detail": f"{type(e).__name__}: {e}"[:200]})


def check_cost(R: dict, out: list) -> None:
    u = Path("ledger/api_usage.csv")
    if not u.exists():
        return
    d = pd.read_csv(u)
    if d.empty:
        return
    prices = (yaml.safe_load(Path("firm/dashboard.yaml").read_text(encoding="utf-8")) or {}).get("prices_per_mtok", {})
    d["ts"] = pd.to_datetime(d["timestamp_utc"], utc=True)
    d["usd"] = [r.input_tokens / 1e6 * prices.get(r.model, {}).get("input", 0) + r.output_tokens / 1e6 * prices.get(r.model, {}).get("output", 0)
                for r in d.itertuples()]
    now = pd.Timestamp(C.now_utc())
    last = d[d["ts"] > now - pd.Timedelta(hours=24)]
    prev = d[(d["ts"] <= now - pd.Timedelta(hours=24)) & (d["ts"] > now - pd.Timedelta(days=8))]
    daily = prev.groupby(prev["ts"].dt.date)["usd"].sum()
    med = float(daily.median()) if len(daily) else 0.0
    cost = float(last["usd"].sum())
    if cost >= float(R["cost_spike_min_usd"]) and (med == 0 or cost > med * float(R["cost_spike_factor"])):
        out.append({"kind": "비용 급증", "title": f"최근 24시간 API ${cost:.2f}", "detail": f"앞선 7일 하루 중간값 ${med:.2f}"})
    lim = yaml.safe_load(Path("firm/limits.yaml").read_text(encoding="utf-8")).get("ai", {})
    cap, mt = lim.get("daily_call_cap"), lim.get("max_tokens")
    if cap and len(last) >= int(cap):
        out.append({"kind": "비용 급증", "title": f"하루 호출 상한 {cap}회 도달", "detail": f"최근 24시간 {len(last)}회"})
    if mt:
        cut = last[last["output_tokens"] >= int(mt)]
        if len(cut):
            out.append({"kind": "비용 급증", "title": f"출력 상한까지 쓴 답변 {len(cut)}건", "detail": ", ".join(cut["job"].astype(str).head(5))})


def check_performance(R: dict, out: list) -> None:
    st_p = Path("ledger/gate_state.json")
    g = json.loads(st_p.read_text(encoding="utf-8")) if st_p.exists() else {}
    if g.get("halted"):
        out.append({"kind": "성적 이상", "title": "킬스위치 발동", "detail": "; ".join(map(str, g.get("reasons", [])))[:300]})
    dd = g.get("dd_pct")
    if isinstance(dd, (int, float)) and dd <= float(R["shadow_dd_pct"]):
        out.append({"kind": "성적 이상", "title": f"섀도 고점 대비 {dd:.2f}%", "detail": f"경보선 {R['shadow_dd_pct']}% (킬스위치 전 경보)"})
    eq_p = Path("ledger/shadow_equity.csv")
    if eq_p.exists():
        eq = pd.read_csv(eq_p)
        e = pd.Series(eq["equity"].values, index=pd.to_datetime(eq["date"])).sort_index()
        try:
            from weekly_summary import spy_close, mdd, ACCOUNT
            spy = spy_close()
        except Exception:
            spy = None
        if spy is not None and len(e) >= 1:
            start = pd.Timestamp(g.get("start_date") or e.index[0])
            sb, sp = spy[spy.index < start], spy[spy.index >= start]
            if len(e) >= 2 and e.index[-1] in spy.index:
                prev_d = e.index[-2]
                s_prev = spy[spy.index <= prev_d]
                if len(s_prev):
                    day_s = (e.iloc[-1] / e.iloc[-2] - 1) * 100
                    day_spy = (spy[e.index[-1]] / s_prev.iloc[-1] - 1) * 100
                    if day_s - day_spy <= float(R["shadow_day_vs_spy_pp"]):
                        out.append({"kind": "성적 이상", "title": f"섀도 하루 {day_s:+.2f}% vs SPY {day_spy:+.2f}%",
                                    "detail": f"{e.index[-1].date()} 차이 {day_s - day_spy:+.2f}%p (경보선 {R['shadow_day_vs_spy_pp']}%p)"})
            if len(sb) and len(sp):
                m_s = mdd(e, ACCOUNT)
                m_spy = mdd(pd.concat([pd.Series([float(sb.iloc[-1])]), sp.reset_index(drop=True)]))
                if m_s is not None and m_spy is not None:
                    ratio = abs(m_s) / abs(min(m_spy, -float(R["mdd_spy_floor_pct"])))
                    if ratio >= float(R["mdd_ratio_warn"]):
                        out.append({"kind": "성적 이상", "title": f"낙폭 비율 {ratio:.2f}배",
                                    "detail": f"섀도 MDD {m_s}% / SPY {m_spy}% (게이트 중지선 2.5배 전 경보)"})
    tk = sorted(Path("desk/tickets").glob("20*.csv"))[-int(R["zero_ticket_days"]):]
    if len(tk) == int(R["zero_ticket_days"]) and all(len(pd.read_csv(f)) == 0 for f in tk):
        out.append({"kind": "성적 이상", "title": f"티켓 {len(tk)}일 연속 0건", "detail": ", ".join(f.stem for f in tk)})


def check_missed_report(R: dict, st: dict, now_kst: datetime, out: list) -> None:
    dc = st["daily_check"]
    prev = prev_check_day(now_kst, list(R["check_weekdays_kst"]))
    if prev < st.get("start_date", "0000"):
        return
    sent = dc.get("sent", {}).get(prev)
    if not sent or sent[11:16] > R["daily_report_deadline_kst"]:
        out.append({"kind": "점검 누락", "title": f"직전 점검일({prev}) 매일 점검 누락",
                    "detail": f"메시지가 {R['daily_report_deadline_kst']}까지 안 나감" + (f" (실제 {sent[11:16]})" if sent else " (보낸 기록 없음)")})


def main() -> int:
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    st = C.load_state()
    st.setdefault("daily_check", {})
    R = rules(st)
    now_kst = C.now_utc().astimezone(C.KST)
    today = now_kst.strftime("%Y-%m-%d")
    out: list = []
    checked = []
    for name, fn in [("실패 실행·숨은 실패", lambda: check_runs(data, R, out)),
                     ("흔한 표시 급증", lambda: check_noise(data, R, st, today, out)),
                     ("결과 누락", lambda: check_outputs(R, out)),
                     ("비용 급증", lambda: check_cost(R, out)),
                     ("성적 이상", lambda: check_performance(R, out)),
                     ("점검 누락", lambda: check_missed_report(R, st, now_kst, out))]:
        try:
            fn()
            checked.append(name)
        except Exception as e:   # 점검 자체가 못 돌면 그것도 이상으로 보고
            out.append({"kind": "점검 오류", "title": f"'{name}' 확인 못 함", "detail": f"{type(e).__name__}: {e}"[:300]})
    res = {"date_kst": today, "anomalies": out, "checked": checked}
    Path(sys.argv[2]).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    C.save_state(st)
    C.commit_push([str(C.STATE)], "chore(autoloop): 프로그램 점검 기록")   # AI 단계 전에 저장 (AI 는 상태 파일을 못 바꿈)
    print(f"프로그램 점검: 이상 {len(out)}건 / 확인 {len(checked)}개 항목")
    for a in out:
        print(f"- [{a['kind']}] {a['title']} — {a['detail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
