"""월 비용 관리 — API 비용(전 부서 + 자동 개발)과 GitHub Actions 사용 시간(비공개 저장소 합계).

  - API: 월 상한 ops/autoloop.json monthly_api_cap_usd (기본 $40)
      80% 넘으면 텔레그램 경고, 100% 면 점검관·연구원 자동 정지 (일일 운영은 계속). 다음 달 1일에 자동 해제
  - Actions: 무료 2,000분(actions_quota_min) 대비 80% 넘으면 텔레그램 경고 (100%도 경고만)
  - 같은 경고는 한 달에 한 번만
점검관 준비 단계(guard.py)가 매일 부른다. 결과는 ops/autoloop.json 의 budget 에 저장 (대시보드가 읽음).
Actions 시간은 실행별 경과 시간을 분 단위로 올림한 추정치 (GitHub 청구는 작업별 올림이라 약간 다를 수 있음).
"""
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yaml

from autoloop import common as C

DEPTS = Path("depts")
REPOS = ["ai-securities", "earnings-ai", "chart-ai", "swing-lab", "momentum-bot"]


def _num(x) -> float:
    return round(float(x), 3)


def api_costs(month: str) -> dict:
    out, notes = {}, []
    prices = (yaml.safe_load(Path("firm/dashboard.yaml").read_text(encoding="utf-8")) or {}).get("prices_per_mtok", {})
    u = Path("ledger/api_usage.csv")
    if u.exists():
        d = pd.read_csv(u)
        d = d[d["timestamp_utc"].astype(str).str.startswith(month)]
        out["본사 운영"] = sum(r.input_tokens / 1e6 * prices.get(r.model, {}).get("input", 0)
                           + r.output_tokens / 1e6 * prices.get(r.model, {}).get("output", 0) for r in d.itertuples())
    a = Path("ledger/autoloop_cost.csv")
    if a.exists():
        d = pd.read_csv(a)
        d = d[d["timestamp_utc"].astype(str).str.startswith(month)]
        c = pd.to_numeric(d["cost_usd"], errors="coerce").fillna(0)
        out["자동 개발(점검관)"] = float(c[d["job"] == "inspector"].sum())
        out["자동 개발(연구원)"] = float(c[d["job"] == "researcher"].sum())
    ch = DEPTS / "chart-ai/results/api_usage.csv"
    if ch.exists():
        d = pd.read_csv(ch)
        d = d[d["date"].astype(str).str.startswith(month)]
        out["차트 AI"] = float(pd.to_numeric(d["cost_usd"], errors="coerce").fillna(0).sum())
    else:
        notes.append("차트 AI 비용 못 읽음")
    ea, found = 0.0, False
    for f in sorted((DEPTS / "earnings-ai/data").glob("*.csv")) if (DEPTS / "earnings-ai/data").exists() else []:
        try:
            d = pd.read_csv(f)
        except Exception:
            continue
        col = next((x for x in ["scored_kst", "scored_at", "accepted_et", "date", "timestamp"] if x in d), None)
        if "cost_usd" in d and col:
            found = True
            ea += pd.to_numeric(d.loc[d[col].astype(str).str.startswith(month), "cost_usd"], errors="coerce").fillna(0).sum()
    if found:
        out["실적 발표 AI"] = float(ea)
    else:
        notes.append("실적 발표 AI 비용 못 읽음")
    return {"items": {k: _num(v) for k, v in out.items()}, "total": _num(sum(out.values())), "notes": notes}


def actions_minutes(month: str) -> dict:
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    per, unknown = {}, []
    start = f"{month}-01"
    for repo in REPOS:
        tok = os.environ.get("GH_TOKEN" if repo == "ai-securities" else "DEPT_READ_TOKEN", "")
        if not tok:
            unknown.append(repo)
            continue
        try:
            info = C.gh("GET", f"https://api.github.com/repos/{owner}/{repo}", token=tok)
            if not info.get("private", True):
                continue   # 공개 저장소는 무료
            mins, page = 0, 1
            while page <= 10:
                b = C.gh("GET", f"https://api.github.com/repos/{owner}/{repo}/actions/runs?per_page=100&page={page}"
                                f"&created=%3E%3D{start}", token=tok).get("workflow_runs", [])
                for r in b:
                    if r.get("status") != "completed" or r.get("conclusion") == "skipped":
                        continue
                    a = datetime.fromisoformat(r["run_started_at"].replace("Z", "+00:00"))
                    z = datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00"))
                    mins += max(1, math.ceil((z - a).total_seconds() / 60)) * int(r.get("run_attempt", 1) or 1)
                if len(b) < 100:
                    break
                page += 1
            per[repo] = mins
        except Exception as e:
            print(f"{repo} 사용 시간 못 읽음: {type(e).__name__}")
            unknown.append(repo)
    return {"per_repo": per, "total": int(sum(per.values())), "unknown": unknown}


def warn_once(st: dict, key: str, text: str) -> None:
    if not st["warned"].get(key):
        st["warned"][key] = C.now_utc().strftime("%Y-%m-%dT%H:%MZ")
        C.send(text)
        C.log(st, f"비용 경고 {key}")


def update(st: dict) -> None:
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    st["warned"] = {k: v for k, v in st.get("warned", {}).items() if k.startswith(month)}
    if st.get("budget_paused") and not str(st.get("budget_paused_month")) == month:
        C.log(st, "새 달 — 월 비용 상한 정지 해제")
        st.pop("budget_paused", None)
        st.pop("budget_paused_month", None)
    cap = float(st.get("monthly_api_cap_usd", 40.0))
    quota = int(st.get("actions_quota_min", 2000))
    api = api_costs(month)
    act = actions_minutes(month)
    st["budget"] = {"month": month, "updated_utc": C.now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "api": api, "api_cap_usd": cap, "actions": act, "actions_quota_min": quota}
    used = api["total"] / cap if cap else 0
    if used >= 1.0:
        if not st.get("budget_paused"):
            st["budget_paused"] = f"{month} API 비용 ${api['total']:.2f} / 상한 ${cap:.0f}"
            st["budget_paused_month"] = month
            C.log(st, "월 API 비용 상한 도달 — 점검관·연구원 정지")
        warn_once(st, f"{month}:api100", f"🛑 이번 달 API 비용이 ${api['total']:.2f} 로 상한 ${cap:.0f} 에 도달했어요. "
                                         "점검관·연구원을 자동으로 멈춥니다 (일일 운영은 계속). 다음 달 1일에 자동으로 다시 켜져요.")
    elif used >= 0.8:
        warn_once(st, f"{month}:api80", f"⚠️ 이번 달 API 비용 ${api['total']:.2f} — 상한 ${cap:.0f} 의 {used * 100:.0f}% 예요. "
                                        "100% 가 되면 점검관·연구원이 멈춰요.")
    au = act["total"] / quota if quota else 0
    if au >= 0.8:
        warn_once(st, f"{month}:actions{'100' if au >= 1 else '80'}",
                  f"⚠️ 이번 달 GitHub Actions 사용 시간 약 {act['total']}분 — 무료 {quota}분의 {au * 100:.0f}% 예요 (추정). "
                  + ("무료 한도를 넘으면 비공개 저장소 실행이 유료가 되거나 멈출 수 있어요." if au >= 1 else ""))
    print(f"API ${api['total']:.2f}/{cap:.0f} ({used * 100:.0f}%), Actions {act['total']}/{quota}분 ({au * 100:.0f}%)")
