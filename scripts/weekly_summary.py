"""텔레그램 주간 요약 — 매주 금요일 미국 장 마감 후 자동 발송 (weekly-summary.yml).

내용: 섀도 수익률·MDD vs SPY / 애널리스트 리그(연구용, 2026-11-24 추가) / 최근 7일 API 비용 / 오류·누락 / 승인 대기 작업
읽기만 한다. 장부·규칙·매매 동작은 바꾸지 않는다.

사용법
  python scripts/weekly_summary.py          텔레그램으로 발송
  python scripts/weekly_summary.py --print  발송하지 않고 화면에만 출력 (점검용)
"""
import json
import os
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import notify as N  # noqa: E402
from home_repo import api_repo, runs_repo, state_repository, state_token  # noqa: E402

ET = ZoneInfo("America/New_York")
ACCOUNT = 100000.0
ROOT = Path("depts")


# ---------- 공통 ----------
def mdd(series: pd.Series, start_peak: float | None = None) -> float | None:
    s = series.dropna()
    if s.empty:
        return None
    peak = s.cummax()
    if start_peak is not None:
        peak = peak.clip(lower=start_peak)
    return round(float((s / peak - 1).min() * 100), 2)


def ret(last: float, base: float) -> float | None:
    return round((last / base - 1) * 100, 2) if base else None


def week_bounds(now_utc: datetime) -> tuple[pd.Timestamp, pd.Timestamp]:
    """이번 주 (미국 동부 기준 월요일 ~ 오늘)."""
    d = now_utc.astimezone(ET).date()
    mon = d - timedelta(days=d.weekday())
    return pd.Timestamp(mon), pd.Timestamp(d)


def spy_close() -> pd.Series | None:
    try:
        import yfinance as yf
        px = yf.download("SPY", period="6mo", auto_adjust=True, progress=False)
        c = px["Close"]
        c = c["SPY"] if isinstance(c, pd.DataFrame) else c
        c.index = pd.to_datetime(c.index).tz_localize(None).normalize()
        return c.dropna()
    except Exception as ex:
        print(f"SPY 가격 받기 실패: {type(ex).__name__}: {ex}")
        return None


# ---------- 1. 섀도 수익률·MDD vs SPY ----------
def shadow_section(wk_start, wk_end, spy) -> tuple[list[str], list[str]]:
    """(본문 줄, 누락 경고 줄)"""
    lines, missing = ["<b>📊 섀도 성적 vs SPY</b>"], []
    eq_p = Path("ledger/shadow_equity.csv")
    st_p = Path("ledger/gate_state.json")
    st = json.loads(st_p.read_text(encoding="utf-8")) if st_p.exists() else {}
    eq = pd.read_csv(eq_p) if eq_p.exists() else pd.DataFrame(columns=["date", "equity"])
    if eq.empty:
        return lines + ["· 장부 기록 없음"], ["섀도 자산 기록(shadow_equity.csv)이 비어 있음"]
    e = pd.Series(eq["equity"].values, index=pd.to_datetime(eq["date"])).sort_index()
    start = pd.Timestamp(st.get("start_date") or e.index[0])

    # 누적 (섀도 시작일 ~)
    acc_ret, acc_mdd = ret(e.iloc[-1], ACCOUNT), mdd(e, ACCOUNT)
    # 이번 주
    before = e[e.index < wk_start]
    wbase = float(before.iloc[-1]) if not before.empty else ACCOUNT
    w = e[(e.index >= wk_start) & (e.index <= wk_end)]
    w_ret = ret(w.iloc[-1], wbase) if not w.empty else None
    w_mdd = mdd(pd.concat([pd.Series([wbase]), w.reset_index(drop=True)])) if not w.empty else None

    s_acc_ret = s_acc_mdd = s_w_ret = s_w_mdd = None
    if spy is not None and not spy.empty:
        sb = spy[spy.index < start]
        sp = spy[spy.index >= start]
        if not sb.empty and not sp.empty:
            base = float(sb.iloc[-1])
            s_acc_ret = ret(float(sp.iloc[-1]), base)
            s_acc_mdd = mdd(pd.concat([pd.Series([base]), sp.reset_index(drop=True)]))
        swb = spy[spy.index < wk_start]
        sw = spy[(spy.index >= wk_start) & (spy.index <= wk_end)]
        if not swb.empty and not sw.empty:
            b = float(swb.iloc[-1])
            s_w_ret = ret(float(sw.iloc[-1]), b)
            s_w_mdd = mdd(pd.concat([pd.Series([b]), sw.reset_index(drop=True)]))
        # 누락: 이번 주 미국 거래일인데 섀도 자산 기록이 없는 날 (섀도 시작일 이후)
        days = [d for d in sw.index if d >= start]
        gaps = [d.strftime("%m-%d") for d in days if d not in e.index]
        if gaps:
            missing.append("섀도 자산 기록 없는 거래일: " + ", ".join(gaps))

    lines.append(f"· 이번 주: 섀도 {N.pct(w_ret)} / SPY {N.pct(s_w_ret)} · MDD 섀도 {N.pct(w_mdd)} / SPY {N.pct(s_w_mdd)}")
    lines.append(f"· 시작({start:%m-%d}) 이후 총 수익률: 섀도 {N.pct(acc_ret)} / SPY {N.pct(s_acc_ret)}"
                 f" · MDD 섀도 {N.pct(acc_mdd)} / SPY {N.pct(s_acc_mdd)}")
    n_days = int((e.index >= start).sum())
    cagr = lambda r: None if r is None or n_days == 0 or r <= -100 else round(((1 + r / 100) ** (252 / n_days) - 1) * 100, 1)
    lines.append(f"· CAGR(연환산, {n_days}거래일): 섀도 {N.pct(cagr(acc_ret), 1)} / SPY {N.pct(cagr(s_acc_ret), 1)}"
                 + (" — 참고·기간 짧음" if n_days < 60 else ""))
    if acc_mdd is not None and s_acc_mdd is not None:
        floor = min(s_acc_mdd, -2.0)          # 게이트 기준 문서: SPY MDD가 2%보다 작으면 2%로 계산
        ratio = abs(acc_mdd) / abs(floor)
        lines.append(f"· 낙폭 비율 {ratio:.2f}배 (게이트 중지선 2.5배, SPY MDD 최소 2%로 계산)")
    lines.append(f"· 가상 계좌 ${e.iloc[-1]:,.0f}" + (" · 🚨 킬스위치 발동" if st.get("halted") else ""))
    return lines, missing


# ---------- 2. 최근 7일 API 비용 ----------
def cost_section(since_utc: datetime) -> list[str]:
    cfg = yaml.safe_load(Path("firm/dashboard.yaml").read_text(encoding="utf-8"))
    prices = cfg.get("prices_per_mtok", {})
    since = since_utc.strftime("%Y-%m-%d")
    items, notes = [], []

    u_p = Path("ledger/api_usage.csv")
    if u_p.exists():
        u = pd.read_csv(u_p)
        u = u[u["timestamp_utc"].astype(str) >= since]
        usd = sum(r.input_tokens / 1e6 * prices.get(r.model, {}).get("input", 0)
                  + r.output_tokens / 1e6 * prices.get(r.model, {}).get("output", 0) for r in u.itertuples())
        items.append(("본사", usd))
        try:
            cap = yaml.safe_load(Path("firm/gate_rules.yaml").read_text(encoding="utf-8"))["ai"]["daily_call_cap"]
            per_day = u["timestamp_utc"].astype(str).str[:10].value_counts()
            hit = sorted(per_day[per_day >= cap].index)
            if hit:
                notes.append(f"하루 호출 상한({cap}회) 도달: {', '.join(hit)}")
        except Exception:
            pass

    c_p = ROOT / "chart-ai" / "results" / "api_usage.csv"
    if c_p.exists():
        c = pd.read_csv(c_p)
        c = c[c["date"].astype(str) >= since]
        daily = c[c["kind"] == "daily"]["cost_usd"].sum()
        other = c[c["kind"] != "daily"]["cost_usd"].sum()
        items.append(("차트 AI", float(daily)))
        if other > 0:
            notes.append(f"차트 AI 일회성 백테스트·진단 ${other:.2f} (운영비 외)")
    else:
        notes.append("차트 AI 비용 기록 못 읽음")

    ea_dir = ROOT / "earnings-ai" / "data"
    ea, found = 0.0, False
    for f in sorted(ea_dir.glob("*.csv")) if ea_dir.exists() else []:
        try:
            df = pd.read_csv(f)
        except Exception:
            continue
        if "cost_usd" not in df:
            continue
        dcol = next((x for x in ["scored_kst", "scored_at", "accepted_et", "date", "timestamp"] if x in df), None)
        if not dcol:
            continue
        found = True
        ea += pd.to_numeric(df.loc[df[dcol].astype(str) >= since, "cost_usd"], errors="coerce").fillna(0).sum()
    if found:
        items.append(("실적 발표 AI", float(ea)))
    else:
        notes.append("실적 발표 AI 비용 기록 못 읽음")

    total = sum(v for _, v in items)
    lines = [f"<b>💵 최근 7일 API 비용 ${total:.2f}</b>",
             "· " + " / ".join(f"{k} ${v:.2f}" for k, v in items)]
    lines += [f"· {N.e(x)}" for x in notes]
    return lines


# ---------- 3. 오류·누락 ----------
# 정기 운영 워크플로 (docs/게이트_2주점검_기준_보완_2026-11-06.md).
# 여기 있는 워크플로는 예약 실행이든 수동 재실행이든 실패하면 '오류'로 센다.
# 그 밖의 수동 실행(백테스트·진단·리허설·연결 시험 등)은 '일회성'으로 따로 적고 오류 건수에 넣지 않는다.
OPS_WORKFLOWS = {
    "ai-securities": {"score.yml", "improve.yml", "evolve.yml", "dashboard.yml", "weekly-summary.yml", "notify.yml",
                      "inspector.yml", "approval-listener.yml", "autoloop-revert.yml",
                      "researcher.yml", "research-shadow.yml"},   # 자동 개발 루프 (2026-11-13~)
    "earnings-ai": {"daily.yml"},
    "chart-ai": {"chart-ai.yml"},
    "swing-lab": {"screener.yml"},
}


def is_ops(repo: str, run: dict) -> bool:
    if run.get("event") == "schedule":          # 예약 실행은 무조건 정기
        return True
    wf = str(run.get("path") or "").split("/")[-1]
    return wf in OPS_WORKFLOWS.get(repo, set())


GATE_START_DEFAULT = "2026-11-05"   # docs/게이트_2주점검_기준.md 점검 기간 시작일 (미국 동부 날짜)


def gate_start() -> str:
    try:
        st = json.loads(Path("ledger/gate_state.json").read_text(encoding="utf-8"))
        return str(st.get("start_date") or GATE_START_DEFAULT)
    except Exception:
        return GATE_START_DEFAULT


def failed_runs(since_utc: datetime) -> tuple[list[str], list[str], list[str], list[str]]:
    """(게이트 기간 정기 작업 실패, 설정 기간 정기 작업 실패, 일회성 실행 실패, 확인 못 한 저장소)

    정기 작업 = OPS_WORKFLOWS 의 워크플로 또는 예약 실행. 예약으로 돌았든 사람이 수동으로 돌렸든 같은 정기 작업이다.
    게이트 기간(시작일 이후, 미국 동부 날짜)의 정기 작업 실패만 오류로 세고, 그 전은 '설정 기간(참고)'.
    """
    from dashboard import all_repos, gh_get, parse_ts
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    start = gate_start()
    ops, setup, oneoff, unknown = [], [], [], []
    for repo in all_repos():
        token = os.environ.get("GH_TOKEN") if repo == "ai-securities" else os.environ.get("DEPT_READ_TOKEN")
        if not owner or not token:
            unknown.append(repo)
            continue
        try:
            q = urllib.parse.urlencode({"per_page": 100, "created": f">={since_utc:%Y-%m-%dT%H:%M:%SZ}"})
            runs = gh_get(f"https://api.github.com/repos/{owner}/{runs_repo(repo)}/actions/runs?{q}", token).get("workflow_runs", [])
        except Exception:
            unknown.append(repo)
            continue
        for r in runs:
            if r.get("conclusion") not in ("failure", "timed_out", "startup_failure"):
                continue
            t = parse_ts(r.get("created_at"))
            how = "예약 실행" if r.get("event") == "schedule" else "수동 실행"
            item = f"{repo} '{r.get('name')}'" + (f" ({t.astimezone(N.KST):%m-%d} {how})" if t else f" ({how})")
            if not is_ops(repo, r):
                oneoff.append(item)
            elif t is None or t.astimezone(ET).strftime("%Y-%m-%d") >= start:
                ops.append(item)
            else:
                setup.append(item)
    return ops, setup, oneoff, unknown


def _list(items: list[str], k: int) -> str:
    return N.e("; ".join(items[:k])) + (f" 외 {len(items) - k}건" if len(items) > k else "")


def error_section(since_utc: datetime, missing: list[str]) -> list[str]:
    fails, setup, oneoff, unknown = failed_runs(since_utc)
    stale = []
    try:
        import dashboard as D
        perf = D.performance()
        if isinstance(perf, dict):
            stale = [f"{r['label']} {r['stale_days']}거래일" for r in perf.get("depts", []) if r.get("is_stale")]
    except Exception:
        pass
    n = len(fails) + len(missing) + len(stale)
    lines = [f"<b>{'✅' if n == 0 else '🔴'} 오류·누락 {n}건</b> (게이트 기간 {gate_start()[5:]}~ 정기 작업 기준)"]
    if fails:
        lines.append("· 정기 작업 실패: " + _list(fails, 6))
    lines += [f"· {N.e(x)}" for x in missing]
    if stale:
        lines.append("· 신호 멈춤: " + N.e(", ".join(stale)))
    if unknown:
        lines.append("· 확인 못 함(토큰 권한): " + N.e(", ".join(unknown)))
    try:
        warn = analyst_len_warning(since_utc)
        if warn:
            lines.append("· " + N.e(warn))
    except Exception:
        pass
    if setup:
        lines.append(f"· 참고(오류 아님) 설정 기간 정기 작업 실패 {len(setup)}건: " + _list(setup, 4))
    if oneoff:
        lines.append(f"· 참고(오류 아님) 일회성 백테스트·진단 실패 {len(oneoff)}건: " + _list(oneoff, 4))
    return lines


# ---------- 3-1. 애널리스트 AI 응답 길이 경고 (표시만) ----------
ANALYST_LEN_WARN = 0.8   # 응답 길이가 출력 상한(firm/limits.yaml ai.max_tokens)의 80%를 넘으면 경고


def analyst_len_warning(since_utc: datetime) -> str | None:
    """최근 7일 애널리스트 AI 응답 중 가장 긴 것이 출력 상한의 80%를 넘으면 경고 한 줄. 아니면 None.

    이미 쌓인 기록(ledger/api_usage.csv)만 읽는다 — AI 호출 없음(비용 $0), 오류 건수·판정에 넣지 않음.
    상한에 닿으면 답변이 잘려 그날 분석이 실패하므로(11-05·11-06 사례) 미리 알리는 용도.
    """
    u_p, l_p = Path("ledger/api_usage.csv"), Path("firm/limits.yaml")
    if not u_p.exists() or not l_p.exists():
        return None
    cap = float(yaml.safe_load(l_p.read_text(encoding="utf-8"))["ai"]["max_tokens"])
    u = pd.read_csv(u_p)
    u = u[(u["timestamp_utc"].astype(str) >= since_utc.strftime("%Y-%m-%d"))
          & u["job"].astype(str).str.startswith("analyst:")]
    out = pd.to_numeric(u["output_tokens"], errors="coerce")
    if cap <= 0 or out.dropna().empty:
        return None
    r = u.loc[out.idxmax()]
    top = float(out.max())
    if top <= cap * ANALYST_LEN_WARN:
        return None
    return (f"⚠️ 경고(오류 아님) 애널리스트 AI 응답 길이 최대 {top:,.0f}토큰 = 상한 {cap:,.0f}의 {top / cap * 100:.0f}%"
            f" ({str(r['job']).split(':', 1)[-1]}, {str(r['timestamp_utc'])[5:10]}) — 상한에 닿으면 답변이 잘려 분석 실패")


# ---------- 4. 승인 대기 작업 ----------
def approval_section() -> list[str]:
    from dashboard import all_repos, gh_get
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    prs, issues, unknown = [], [], []
    for repo in all_repos():
        token = os.environ.get("GH_TOKEN") if repo == "ai-securities" else os.environ.get("DEPT_READ_TOKEN")
        if not owner or not token:
            unknown.append(repo)
            continue
        try:
            for p in gh_get(f"https://api.github.com/repos/{owner}/{api_repo(repo)}/pulls?state=open&per_page=50", token):
                prs.append(f"{repo} #{p['number']} {p['title'][:40]}")
            if repo == "ai-securities":   # 주간 개선 회의 제안은 장부 저장소 Issue로 올라옴 (공개 엔진 분리 뒤에는 비공개 저장소)
                for i in gh_get(f"https://api.github.com/repos/{state_repository()}/issues?state=open&per_page=50", state_token()):
                    if "pull_request" not in i:
                        issues.append(f"#{i['number']} {i['title'][:40]}")
                    elif state_repository() != os.environ.get("GITHUB_REPOSITORY", ""):   # 문서·규칙 PR (비공개 저장소)
                        prs.append(f"{repo}(장부) #{i['number']} {i['title'][:40]}")
        except Exception:
            unknown.append(repo)
    lines = [f"<b>🕒 승인 대기 {len(prs) + len(issues)}건</b>"]
    lines += [f"· PR {N.e(x)}" for x in prs[:6]]
    lines += [f"· 제안 {N.e(x)}" for x in issues[:6]]
    if not prs and not issues and not unknown:
        lines.append("· 없음")
    if unknown:
        lines.append("· 확인 못 함: " + N.e(", ".join(unknown)))
    return lines


def league_section() -> list[str]:
    """애널리스트 리그 요약 (연구용 진화 엔진, 저장소 기록만 읽음 — AI 호출·외부 다운로드 없음).

    기준: docs/research/진화엔진_기준.md. 판정은 기록용이고 비중·등록부에 반영하지 않는다.
    """
    import importlib.util   # 이름이 겹치는 scripts/research/engine.py 와 섞이지 않게 파일 경로로 불러옴
    spec = importlib.util.spec_from_file_location(
        "evolution_engine", Path(__file__).resolve().parent / "research" / "evolution" / "engine.py")
    EV = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(EV)
    picks, watch = EV.build_records(EV.load())
    rows = sorted(EV.league(picks, watch), key=lambda r: -(r["mean_R"] if r["mean_R"] == r["mean_R"] else -9))
    lines = ["📊 <b>애널리스트 리그</b> (연구용 · 10일 SPY 대비 · 비용 반영)"]
    for r in rows[:6]:
        m = f"{r['mean_R']:+.2f}R" if r["mean_R"] == r["mean_R"] else "–"
        h = f"{r['hit'] * 100:.0f}%" if r["hit"] == r["hit"] else "–"
        lines.append(f"· {N.e(r['dept'])} {m} · 적중 {h} · n={r['n']} → {N.e(r['verdict'])}")
    if not rows:
        lines.append("· 채점된 추천 없음")
    return lines


def text(now_utc: datetime | None = None) -> str:
    now_utc = now_utc or datetime.now(timezone.utc)
    wk_start, wk_end = week_bounds(now_utc)
    since = now_utc - timedelta(days=7)
    spy = spy_close()
    sh, missing = shadow_section(wk_start, wk_end, spy)
    parts = [f"🗓 <b>AI 증권사 · 주간 요약</b> ({wk_start:%m-%d} ~ {wk_end:%m-%d}, 미국 장 기준)", "\n".join(sh)]
    for fn in (league_section, lambda: cost_section(since), lambda: error_section(since, missing), approval_section):
        try:
            parts.append("\n".join(fn()))
        except Exception as ex:   # 한 항목이 실패해도 나머지는 보냄
            parts.append(f"(항목 계산 실패: {N.e(type(ex).__name__)})")
    link = N.dash_link()
    if link:
        parts.append(f'<a href="{link}">대시보드 열기</a>')
    return "\n\n".join(parts)


def main() -> None:
    try:
        t = text()
        if "--print" in sys.argv:
            print(t)
            return
        N.send(t)
        print("주간 요약 전송 완료")
    except Exception as ex:   # 전송 실패: 실패 코드로 끝내서 실행 기록에 '실패'로 남김
        print(f"주간 요약 전송 실패: {type(ex).__name__}: {ex}")
        sys.exit(1)


if __name__ == "__main__":
    main()
