"""부서 현황 조사

depts/ 아래에 내려받은 각 부서 저장소(earnings-ai, swing-lab, chart-ai)를 훑어서
- 파일 구성
- 자동 실행 일정(cron)
- 최근 커밋
- 결과물로 보이는 데이터 파일과 그 열 구조
를 reports/inventory.md 한 장으로 정리한다.
부서 저장소는 읽기만 하고 절대 수정하지 않는다.
"""
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

DEPTS = ["earnings-ai", "swing-lab", "chart-ai"]
DATA_EXT = {".csv", ".xlsx", ".xls", ".json", ".parquet"}
ROOT = Path("depts")
OUT = Path("reports/inventory.md")
LIST_LIMIT = 15      # 목록에 보여줄 데이터 파일 수
PREVIEW_LIMIT = 3    # 내용까지 미리볼 최신 파일 수


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "core.quotepath=off", "-C", str(repo), *args],
        capture_output=True, text=True,
    )
    return result.stdout


def last_changed(repo: Path) -> dict[str, datetime]:
    """파일별 마지막 커밋 시각. git log는 최신순이라 처음 본 시각이 마지막 변경 시각."""
    seen: dict[str, datetime] = {}
    current = None
    for line in git(repo, "log", "--name-only", "--format=@@%cI").splitlines():
        if line.startswith("@@"):
            current = datetime.fromisoformat(line[2:]).astimezone(timezone.utc)
        elif line.strip() and line not in seen and current is not None:
            seen[line] = current
    return seen


def table(df: pd.DataFrame) -> str:
    cols = ", ".join(map(str, df.columns))
    return f"열({len(df.columns)}개): {cols}\n```\n{df.to_string(index=False)}\n```"


def preview(path: Path) -> str:
    try:
        suffix = path.suffix.lower()
        if suffix == ".csv":
            return table(pd.read_csv(path, nrows=3))
        if suffix in {".xlsx", ".xls"}:
            sheets = pd.read_excel(path, sheet_name=None, nrows=3)
            return "\n".join(f"시트 `{name}` — {table(df)}" for name, df in sheets.items())
        if suffix == ".parquet":
            return table(pd.read_parquet(path).head(3))
        if suffix == ".json":
            text = path.read_text(encoding="utf-8", errors="replace")[:600]
            return f"```\n{text}\n```"
    except Exception as e:  # 미리보기 실패는 보고만 하고 계속 진행
        return f"미리보기 실패: {type(e).__name__}: {e}"
    return ""


def schedules(repo: Path) -> list[str]:
    wf_dir = repo / ".github" / "workflows"
    lines = []
    if wf_dir.exists():
        for wf in sorted(wf_dir.glob("*.y*ml")):
            text = wf.read_text(encoding="utf-8", errors="replace")
            crons = [l.strip() for l in text.splitlines() if "cron" in l]
            lines.append(f"- `{wf.name}`: {' / '.join(crons) if crons else 'cron 없음'}")
    return lines or ["- 워크플로 없음"]


def report_dept(name: str) -> list[str]:
    repo = ROOT / name
    out = [f"## {name}", ""]
    if not (repo / ".git").exists():
        return out + ["**가져오기 실패** — 저장소 이름 또는 토큰 권한(Contents: Read-only)을 확인하세요.", ""]

    files = [p for p in repo.rglob("*")
             if p.is_file() and ".git" not in p.relative_to(repo).parts]
    ext = Counter(p.suffix.lower() or "(확장자 없음)" for p in files)

    out += ["### 파일 구성", "", "- " + ", ".join(f"{k} {v}개" for k, v in ext.most_common()), ""]
    out += ["### 자동 실행 일정 (cron, UTC)", "", *schedules(repo), ""]
    out += ["### 최근 커밋 5개", ""]
    out += [f"- {l}" for l in git(repo, "log", "-n", "5", "--format=%cI  %s").splitlines()]
    out.append("")

    changed = last_changed(repo)
    data = []
    for p in files:
        if p.suffix.lower() in DATA_EXT:
            rel = p.relative_to(repo).as_posix()
            data.append((changed.get(rel), rel, p))
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    data.sort(key=lambda x: (x[0] or oldest, x[1]), reverse=True)

    out += [f"### 데이터 파일 (최근 변경순, 총 {len(data)}개 중 {min(len(data), LIST_LIMIT)}개)", ""]
    if not data:
        out.append("- 없음 — 결과물을 저장소에 커밋하지 않고 Actions artifact로만 남기는지 확인 필요")
    for when, rel, _ in data[:LIST_LIMIT]:
        stamp = when.strftime("%Y-%m-%d %H:%M UTC") if when else "커밋 기록 없음"
        out.append(f"- `{rel}` — {stamp}")
    out.append("")

    for _, rel, p in data[:PREVIEW_LIMIT]:
        out += [f"#### 미리보기: `{rel}`", "", preview(p), ""]
    return out


def main() -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = ["# 부서 현황 보고서", "", f"생성: {now}", ""]
    for name in DEPTS:
        lines += report_dept(name)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"저장 완료: {OUT}")


if __name__ == "__main__":
    main()
