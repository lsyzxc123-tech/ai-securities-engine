"""점검관 입력 자료 모으기 — 최근 실행 기록·단계 결과·로그 속 숨은 실패를 한 파일로 정리한다.

점검관(Claude)은 GitHub에 직접 접근하지 않고 이 파일과 저장소 파일만 읽는다.
사용법: python3 scripts/autoloop/collect.py <출력 md 경로> [시간 범위(기본 26)] [출력 json 경로]
json 에는 프로그램 점검(rules_check.py)용 실행 목록이 들어간다.
"""
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoloop.common import KST  # noqa: E402

REPOS = ["ai-securities", "earnings-ai", "chart-ai", "swing-lab"]
# 로그에서 '단계는 성공했지만 안에서 실패' 를 찾는 표시
MARK = re.compile(r"실패|생략|오류|Traceback|Error|error:|::warning::|KeyError|JSONDecodeError|건너뜀|못 ?받|잘림")
NOISE = re.compile(r"Node\.js 20 is deprecated|DeprecationWarning|punycode|git config|##\[group\]|##\[endgroup\]")


def token(repo: str) -> str:
    return os.environ.get("GH_TOKEN" if repo == "ai-securities" else "DEPT_READ_TOKEN", "")


def get(url: str, tok: str, raw: bool = False):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "autoloop"})
    req.add_unredirected_header("Authorization", f"Bearer {tok}")   # 로그 다운로드 주소로 넘어갈 때 토큰을 보내지 않음
    with urllib.request.urlopen(req, timeout=60) as r:
        b = r.read().decode("utf-8", "replace")
    return b if raw else __import__("json").loads(b)


def main() -> None:
    out = Path(sys.argv[1])
    hours = int(sys.argv[2]) if len(sys.argv) > 2 else 26
    jpath = Path(sys.argv[3]) if len(sys.argv) > 3 else None
    records, unreadable = [], []
    owner = os.environ["GITHUB_REPOSITORY_OWNER"]
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    lines = [f"# 실행 기록 ({since.astimezone(KST):%m-%d %H:%M} 이후, 한국 시간)", ""]
    for repo in REPOS:
        tok = token(repo)
        base = f"https://api.github.com/repos/{owner}/{repo}"
        lines.append(f"## {repo}")
        if not tok:
            lines += ["- 토큰 없음 — 확인 못 함", ""]
            unreadable.append(repo)
            continue
        try:
            runs = get(f"{base}/actions/runs?per_page=100&created=>={since:%Y-%m-%dT%H:%M:%SZ}", tok)["workflow_runs"]
        except Exception as e:
            lines += [f"- 실행 목록 못 읽음: {type(e).__name__}: {e}", ""]
            unreadable.append(repo)
            continue
        if not runs:
            lines += ["- 실행 없음", ""]
        for r in sorted(runs, key=lambda x: x["created_at"]):
            t = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")).astimezone(KST)
            how = "예약" if r["event"] == "schedule" else ("수동" if r["event"] == "workflow_dispatch" else r["event"])
            lines.append(f"- {t:%m-%d %H:%M} '{r['name']}' ({r['path'].split('/')[-1]}, {how}, 시도 {r.get('run_attempt', 1)}) "
                         f"→ **{r.get('conclusion') or r.get('status')}** run_id={r['id']}")
            rec = {"repo": repo, "name": r["name"], "path": r["path"], "event": r["event"], "id": r["id"],
                   "created_at": r["created_at"], "attempt": int(r.get("run_attempt", 1) or 1),
                   "conclusion": r.get("conclusion") or r.get("status"), "earlier": [], "failed_steps": [], "marks": []}
            records.append(rec)
            if r.get("conclusion") in ("skipped", "cancelled", None):
                continue
            # 재실행된 경우 앞선 시도 결과
            for n in range(1, int(r.get("run_attempt", 1))):
                try:
                    a = get(f"{base}/actions/runs/{r['id']}/attempts/{n}", tok)
                    lines.append(f"  - 앞선 시도 {n}: **{a.get('conclusion')}**")
                    rec["earlier"].append(a.get("conclusion"))
                except Exception as e:
                    lines.append(f"  - 앞선 시도 {n}: 못 읽음 ({type(e).__name__})")
            try:
                jobs = get(f"{base}/actions/runs/{r['id']}/jobs?filter=all&per_page=50", tok)["jobs"]
            except Exception as e:
                lines.append(f"  - 단계 못 읽음 ({type(e).__name__})")
                continue
            for j in jobs:
                badsteps = [s["name"] for s in j.get("steps", []) if s.get("conclusion") not in ("success", "skipped", None)]
                if badsteps:
                    rec["failed_steps"] += badsteps
                    lines.append(f"  - 작업 '{j['name']}' 시도 {j.get('run_attempt')}: 실패 단계 {', '.join(badsteps)}")
                try:
                    log = get(f"{base}/actions/jobs/{j['id']}/logs", tok, raw=True)
                except Exception as e:
                    lines.append(f"  - 로그 못 읽음 ({type(e).__name__})")
                    continue
                hits = [ln[29:].strip() if len(ln) > 29 and ln[4] == "-" else ln.strip()
                        for ln in log.splitlines() if MARK.search(ln) and not NOISE.search(ln)]
                rec["marks"] += hits[:200]
                if hits:
                    lines.append(f"  - 로그 속 실패·경고 표시 {len(hits)}줄 (작업 '{j['name']}' 시도 {j.get('run_attempt')}):")
                    lines += [f"    > {h[:220]}" for h in hits[:25]]
                    if len(hits) > 25:
                        lines.append(f"    > … 외 {len(hits) - 25}줄")
        lines.append("")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if jpath:
        jpath.write_text(json.dumps({"hours": hours, "since_utc": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                     "runs": records, "unreadable": unreadable}, ensure_ascii=False), encoding="utf-8")
    print(f"점검 자료 {len(lines)}줄 → {out}")


if __name__ == "__main__":
    main()
