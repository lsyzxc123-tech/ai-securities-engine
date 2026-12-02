"""PR 단계 판정 — auto-merge-ok 검사 (2026-11-24 사용자 결정, CLAUDE.md '승인 4단계').

바뀐 파일을 ops/level4_paths.txt 와 대조해 PR 의 단계(1~4)를 정하고, 자동 머지해도 되는지 판정한다.
  - 4단계 경로·줄·규모 한도에 걸리면 → level 4 (라벨 level-4, 자동 머지 금지)
  - 3단계인데 판정 전 금지 기간이거나 PR 본문에 '되돌리기 SHA' 가 없으면 → 자동 머지 금지 (단계는 3 그대로)
  - 11/24 까지 열린 PR → 자동 머지 금지 (사용자 승인 대상)

읽기만 한다 (git diff). 외부 라이브러리·API 호출 없음.

사용:
  python scripts/pr_level.py --rules ops/level4_paths.txt --base origin/main --head HEAD \
      [--created 2026-11-25T01:00:00Z] [--body-file body.txt] [--today 2026-11-26] [--out result.json]
종료 코드: 0 = 자동 머지 가능, 1 = 자동 머지 금지, 2 = 검사 자체 오류
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))

LEVEL1 = [r"^docs/", r"^reports/", r"^[^/]+\.md$"]
LEVEL2 = [r"^scripts/research/", r"^data/research/", r"^docs/research/"]
LEVEL2_NEW_ONLY = [r"^tests/research_[^/]*\.py$", r"^research/prereg/"]
# 줄 수 한도에서 빼는 곳 (문서·자료·연구용)
NOT_CODE = [r"\.md$", r"^docs/", r"^reports/", r"^data/", r"^desk/", r"^ledger/"] + LEVEL2 + LEVEL2_NEW_ONLY
REVERT_RE = re.compile(r"되돌리기\s*SHA\s*[:：]\s*`?[0-9a-f]{7,40}\b", re.I)


# ---------- 규칙 파일 ----------
def parse_rules(text: str) -> dict:
    rules = {"file": [], "exist": [], "line": [], "limit": {},
             "keep": [],   # 줄을 빼거나(수정 포함) 파일을 지우·옮기면 4단계, 줄 추가만은 그대로 (2026-11-30 사용자 결정 — smoke 시험 추가)
             "new": [],    # 새 파일 추가만 4단계 (새 워크플로 = Actions 사용량) "freeze_level3_until": None, "user_pr_until": None,
             "freeze_path": [],   # (날짜, 경로 정규식) — 그 날짜(KST)까지 그 경로를 바꾸는 PR 은 자동 머지 금지 (단계는 그대로)
             "cat": {}}   # 규칙 → 분류 이름 (목록 파일의 '# ── 제목 ──' 줄, PR 댓글에 씀)
    cat = "기타"
    for n, raw in enumerate(text.splitlines(), 1):
        h = re.match(r"^#\s*──\s*(.+?)\s*──\s*$", raw.strip())
        if h:
            cat = h.group(1)
            continue
        line = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
        if not line or line.startswith("#"):
            continue
        kind, _, rest = line.partition(" ")
        rest = rest.strip()
        try:
            if kind in ("file", "exist", "keep", "new"):
                re.compile(rest)
                rules[kind].append(rest)
                rules["cat"][(kind, rest)] = cat
            elif kind == "line":
                path_re, sep, line_re = rest.partition(" :: ")
                if not sep:
                    raise ValueError("' :: ' 구분자 없음")
                re.compile(path_re), re.compile(line_re)
                rules["line"].append((path_re.strip(), line_re.strip()))
                rules["cat"][("line", path_re.strip(), line_re.strip())] = cat
            elif kind == "limit":
                name, val = rest.split()
                rules["limit"][name] = int(val)
                rules["cat"][("limit",)] = cat
            elif kind == "freeze_path":
                until, _, pat = rest.partition(" ")
                pat = pat.strip()
                if not pat:
                    raise ValueError("freeze_path 형식: <YYYY-MM-DD> <정규식>")
                re.compile(pat)
                rules["freeze_path"].append((date.fromisoformat(until.strip()), pat))
            elif kind in ("freeze_level3_until", "user_pr_until"):
                rules[kind] = date.fromisoformat(rest)
            else:
                raise ValueError(f"모르는 종류 '{kind}'")
        except (ValueError, re.error) as e:
            raise ValueError(f"규칙 파일 {n}번째 줄 오류: {raw!r} ({e})") from e
    return rules


def _m(path: str, pats) -> bool:
    return any(re.search(p, path) for p in pats)


# ---------- git ----------
def _git(*args: str) -> str:
    return subprocess.run(["git", "-c", "core.quotepath=false", *args], check=True,
                          capture_output=True, text=True, encoding="utf-8").stdout


def git_changes(base: str, head: str) -> list[dict]:
    """base...head(공통 조상 기준) 사이 바뀐 파일과 더한·뺀 줄."""
    out = _git("diff", "--name-status", "-M", "-z", f"{base}...{head}")
    parts = [p for p in out.split("\0") if p != ""]
    changes, i = [], 0
    while i < len(parts):
        st = parts[i]
        if st[0] in "RC":
            old, new = parts[i + 1], parts[i + 2]
            i += 3
        else:
            old = new = parts[i + 1]
            i += 2
        changes.append({"status": st[0], "path": new, "old_path": old, "added": [], "removed": []})
    for c in changes:
        paths = {c["old_path"], c["path"]}
        diff = _git("diff", "-U0", "--no-color", "-M", f"{base}...{head}", "--", *paths)
        for ln in diff.splitlines():
            if ln.startswith("+++") or ln.startswith("---"):
                continue
            if ln.startswith("+"):
                c["added"].append(ln[1:])
            elif ln.startswith("-"):
                c["removed"].append(ln[1:])
    return changes


# ---------- 판정 ----------
def level_of(c: dict) -> int:
    paths = {c["path"], c["old_path"]}
    if all(_m(p, LEVEL1) for p in paths) and not any(_m(p, LEVEL2) for p in paths):
        return 1
    if all(_m(p, LEVEL2) for p in paths):
        return 2
    if c["status"] == "A" and _m(c["path"], LEVEL2_NEW_ONLY):
        return 2
    return 3


def classify(changes: list[dict], rules: dict, today: date | None = None,
             created: datetime | None = None, body: str | None = None) -> dict:
    hits: list[str] = []          # 4단계 사유
    blocks: list[str] = []        # 4단계는 아니지만 자동 머지 금지 사유
    groups: dict[str, list[str]] = {}   # 분류 이름 → 걸린 파일 (PR 댓글용)
    cats = rules.get("cat", {})

    def grp(key, item):
        g = groups.setdefault(cats.get(key, "기타"), [])
        if item not in g:
            g.append(item)
    level = 1 if changes else 1
    for c in changes:
        level = max(level, level_of(c))
        paths = {c["path"], c["old_path"]}
        for p in sorted(paths):
            for pat in rules["file"]:
                if re.search(pat, p):
                    hits.append(f"{p}: 4단계 경로 ({pat})")
                    grp(("file", pat), p)
        if c["status"] != "A":
            for pat in rules["exist"]:
                if re.search(pat, c["old_path"]):
                    hits.append(f"{c['old_path']}: 기존 파일 수정·삭제 금지 경로 ({pat})")
                    grp(("exist", pat), c["old_path"])
        for pat in rules["keep"]:
            if re.search(pat, c["old_path"]) and (c["status"] in "DR" or any(x.strip() for x in c["removed"])):
                what = "파일 삭제·이름 변경" if c["status"] in "DR" else f"줄 {sum(1 for x in c['removed'] if x.strip())}개 빼거나 고침"
                hits.append(f"{c['old_path']}: {what} — 추가만 허용 경로 ({pat})")
                grp(("keep", pat), c["old_path"])
        if c["status"] == "A":
            for pat in rules["new"]:
                if re.search(pat, c["path"]):
                    hits.append(f"{c['path']}: 새 파일 추가 금지 경로 ({pat})")
                    grp(("new", pat), c["path"])
        for path_re, line_re in rules["line"]:
            if not any(re.search(path_re, p) for p in paths):
                continue
            for sign, lines in (("+", c["added"]), ("-", c["removed"])):
                for ln in lines:
                    if re.search(line_re, ln):
                        hits.append(f"{c['path']}: 바뀐 줄 '{sign}{ln.strip()[:80]}' ({line_re[:40]})")
                        grp(("line", path_re, line_re), f"{c['path']} (`{sign}{ln.strip()[:60]}`)")
                        break

    lim = rules["limit"]
    n_del = sum(1 for c in changes if c["status"] == "D")
    n_ren = sum(1 for c in changes if c["status"] == "R")
    code = sum(len(c["added"]) + len(c["removed"]) for c in changes
               if not (_m(c["path"], NOT_CODE) and _m(c["old_path"], NOT_CODE)))
    if "deleted_files" in lim and n_del >= lim["deleted_files"]:
        hits.append(f"파일 {n_del}개 삭제 (한도 {lim['deleted_files']}개 이상 = 대량 삭제)")
        grp(("limit",), hits[-1])
    if "renamed_files" in lim and n_ren >= lim["renamed_files"]:
        hits.append(f"파일 {n_ren}개 이동·이름 변경 (한도 {lim['renamed_files']}개 이상 = 구조 개편)")
        grp(("limit",), hits[-1])
    if "code_lines" in lim and code > lim["code_lines"]:
        hits.append(f"코드 {code}줄 변경 (한도 {lim['code_lines']}줄 초과 = 3단계 안전 조건 ① 미달)")
        grp(("limit",), hits[-1])

    hits = list(dict.fromkeys(hits))
    if hits:
        level = 4

    today = today or datetime.now(KST).date()
    if level == 3:
        fz = rules.get("freeze_level3_until")
        if fz and today <= fz:
            blocks.append(f"{fz} (KST)까지 3단계 자동 머지 금지 — 11/25 재점검 판정 전 관찰 기간")
        if body is not None and not REVERT_RE.search(body):
            blocks.append("PR 본문에 '되돌리기 SHA: <커밋>' 줄 없음 (3단계 안전 조건 ③)")
    for until, pat in rules.get("freeze_path", []):
        if today > until:
            continue
        for c in changes:
            hit = next((p for p in sorted({c["path"], c["old_path"]}) if re.search(pat, p)), None)
            if hit:
                blocks.append(f"{hit}: {until} (KST)까지 동결 경로 — 2차 재점검 판정 전 변경 금지 ({pat})")
    up = rules.get("user_pr_until")
    if up and created is not None and created.astimezone(KST).date() <= up:
        blocks.append(f"{up} (KST)까지 열린 PR — 사용자 승인 대상")

    return {"level": level, "level4": level == 4, "auto_merge_ok": level < 4 and not blocks,
            "reasons": hits, "blocks": blocks, "groups": groups, "files": len(changes), "code_lines": code}


def summary_md(r: dict) -> str:
    head = "✅ 자동 머지 가능" if r["auto_merge_ok"] else ("⛔ 4단계 — 사용자 \"승인\" 뒤 머지" if r["level4"]
                                                     else "⛔ 자동 머지 금지")
    out = [f"## auto-merge-ok: {head}", "", f"- 단계: **{r['level']}** · 바뀐 파일 {r['files']}개 · 코드 {r['code_lines']}줄"]
    if r["reasons"]:
        out += ["", "### 4단계 사유"] + [f"- {x}" for x in r["reasons"][:30]]
        if len(r["reasons"]) > 30:
            out.append(f"- … 외 {len(r['reasons']) - 30}건")
    if r["blocks"]:
        out += ["", "### 자동 머지 금지 사유"] + [f"- {x}" for x in r["blocks"]]
    return "\n".join(out) + "\n"


COMMENT_MARK = "<!-- auto-merge-ok -->"


def comment_md(r: dict, pr: int | None = None) -> str:
    """PR 댓글 — 휴대폰에서 PR 만 열어도 왜 막혔는지 보이게 쉬운 한국어로 (2026-11-24 사용자 승인)."""
    ask = f'"승인 #{pr}"' if pr else '"승인"'
    if r["auto_merge_ok"]:
        return f"{COMMENT_MARK}\n✅ **자동 머지 가능** (단계 {r['level']}) — 앞서 막혔던 이유가 모두 풀렸습니다.\n"
    if r["level4"]:
        out = [COMMENT_MARK, "⛔ **사용자 승인 필요 (4단계)** — 이 PR 은 자동 머지되지 않습니다.", "", "**왜**"]
        for g, items in r.get("groups", {}).items():
            shown = ", ".join(items[:4]) + (f" 외 {len(items) - 4}개" if len(items) > 4 else "")
            out.append(f"- {g}: {shown}")
        if r["blocks"]:
            out += [f"- (함께) {b}" for b in r["blocks"]]
        out += ["", f"**할 일**: 내용이 괜찮으면 Claude 채팅에 이렇게 답하세요 → {ask} (아니면 그대로 두면 됩니다)"]
    else:
        out = [COMMENT_MARK, f"⏸ **자동 머지 보류** (단계 {r['level']}) — 4단계는 아니지만 지금은 자동 머지하지 않습니다.", "", "**왜**"]
        out += [f"- {b}" for b in r["blocks"]]
        out += ["", f"**할 일**: 기간 규칙이면 기다리면 됩니다. 사용자 승인 대상이면 Claude 채팅에 → {ask}"]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules", default="ops/level4_paths.txt")
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--created")
    ap.add_argument("--body-file")
    ap.add_argument("--today")
    ap.add_argument("--out")
    ap.add_argument("--comment-out", help="PR 댓글 내용을 쓸 파일")
    ap.add_argument("--pr", type=int)
    a = ap.parse_args(argv)
    try:
        rules = parse_rules(Path(a.rules).read_text(encoding="utf-8"))
        changes = git_changes(a.base, a.head)
    except Exception as e:  # 검사가 못 돌면 안전하게 '자동 머지 금지'
        print(f"검사 오류 — 자동 머지 금지: {e}")
        return 2
    created = datetime.fromisoformat(a.created.replace("Z", "+00:00")) if a.created else None
    body = Path(a.body_file).read_text(encoding="utf-8") if a.body_file else None
    today = date.fromisoformat(a.today) if a.today else None
    r = classify(changes, rules, today=today, created=created, body=body)
    print(summary_md(r))
    if a.out:
        Path(a.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.comment_out:
        Path(a.comment_out).write_text(comment_md(r, a.pr), encoding="utf-8")
    return 0 if r["auto_merge_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
