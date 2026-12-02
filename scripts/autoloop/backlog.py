"""연구 과제 목록 (docs/research_backlog.md) 읽기·추가·상태 바꾸기.

표 한 줄 = 과제 하나:  | ID | 상태 | 우선 | 과제 | 출처 | 추가일 |
상태: 대기 · 진행 · 합격(섀도) · 불합격 · 보류
"""
import re
from pathlib import Path

from autoloop.common import KST, now_utc

PATH = Path("docs/research_backlog.md")
ROW = re.compile(r"^\|\s*(R-\d{3})\s*\|\s*([^|]+?)\s*\|\s*(\d+)\s*\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|\s*([^|]*?)\s*\|\s*$")


def rows() -> list[dict]:
    out = []
    for ln in PATH.read_text(encoding="utf-8").splitlines():
        m = ROW.match(ln)
        if m:
            out.append(dict(zip(["id", "status", "prio", "title", "source", "added"], m.groups())))
    return out


def _clean(x: str) -> str:
    return re.sub(r"[|\n\r]+", " ", x).strip()[:200]


def add(title: str, source: str, prio: int = 5) -> str:
    rs = rows()
    rid = f"R-{max([int(r['id'][2:]) for r in rs] or [0]) + 1:03d}"
    line = f"| {rid} | 대기 | {prio} | {_clean(title)} | {_clean(source)} | {now_utc().astimezone(KST):%Y-%m-%d} |"
    lines = PATH.read_text(encoding="utf-8").splitlines()
    last = max(i for i, ln in enumerate(lines) if ROW.match(ln) or ln.startswith("|---"))
    lines.insert(last + 1, line)
    PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return rid


def set_status(rid: str, status: str) -> None:
    lines = PATH.read_text(encoding="utf-8").splitlines()
    for i, ln in enumerate(lines):
        m = ROW.match(ln)
        if m and m.group(1) == rid:
            g = list(m.groups())
            g[1] = status
            lines[i] = "| " + " | ".join(g) + " |"
    PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def next_task() -> dict | None:
    """'진행' 중인 과제가 있으면 그것, 없으면 '대기' 중 우선순위(작은 수)·추가일 순 첫 과제."""
    rs = rows()
    doing = [r for r in rs if r["status"] == "진행"]
    if doing:
        return doing[0]
    wait = sorted([r for r in rs if r["status"] == "대기"], key=lambda r: (int(r["prio"]), r["added"], r["id"]))
    return wait[0] if wait else None
