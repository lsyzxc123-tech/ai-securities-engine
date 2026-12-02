"""Claude 단계(claude-code-action) 결과 판정 — 액션의 '턴 초과' 실패만으로 작업물을 버리지 않게 한다.

배경: 2026-11-15 연구원 실행(run 43668125767)에서 ① 사전 등록이 subtype=success 로 끝났는데
num_turns 17 이 --max-turns 15 를 넘었다는 이유로 액션이 실패 처리 → 사전 등록 커밋·②·③ 이 전부 건너뜀.

판정 (액션이 실패로 끝났을 때만 다시 본다)
  execution_file 의 마지막 result 가 subtype=success, is_error=false 이고
  허용 파일(예: 사전 등록 파일)이 실제로 있으면 → 성공으로 본다 (턴 초과면 경고 한 줄)
  그 밖 → 실패 그대로
비용 기록은 이 판정과 무관하게 앞 단계(cost.py)에서 그대로 한다.

사용법: python3 scripts/autoloop/claude_check.py <단계 id> <액션 outcome> <execution_file> <max_turns> <허용 파일>
GITHUB_OUTPUT 에 ok=true/false, warn=<경고 한 줄>, ignore=<check_steps 가 무시할 단계 id> 를 남긴다.
"""
import json
import os
import sys
from pathlib import Path


def last_result(p: str) -> dict | None:
    try:
        data = json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None
    items = data if isinstance(data, list) else [data]
    for it in reversed(items):
        if isinstance(it, dict) and it.get("type") == "result":
            return it
    return None


def judge(outcome: str, exec_file: str, max_turns: int, allowed: str) -> tuple[bool, bool, str]:
    """(ok, 액션 실패를 덮어썼는지, 경고)."""
    res = last_result(exec_file) if exec_file else None
    turns = (res or {}).get("num_turns")
    warn = f"턴 초과({turns}/{max_turns})" if isinstance(turns, int) and turns > max_turns else ""
    if outcome == "success":
        return True, False, warn
    if outcome != "failure" or res is None:
        return False, False, ""
    if res.get("subtype") == "success" and res.get("is_error") is False and allowed and Path(allowed).is_file():
        return True, True, warn or "액션 실패로 끝났지만 결과·파일 정상"
    return False, False, ""


def main() -> int:
    step, outcome, exec_file, max_turns, allowed = sys.argv[1:6]
    ok, overridden, warn = judge(outcome, exec_file, int(max_turns), allowed)
    label = {"c1": "①", "c2": "②"}.get(step, step)
    kv = {"ok": "true" if ok else "false", "warn": f"{label} {warn}" if warn else "", "ignore": step if overridden else ""}
    print(f"{step}: 액션 {outcome} → 판정 {'성공' if ok else '실패'}" + (f" (경고: {warn})" if warn else ""))
    if p := os.environ.get("GITHUB_OUTPUT"):
        with open(p, "a", encoding="utf-8") as f:
            for k, v in kv.items():
                f.write(f"{k}={v}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
