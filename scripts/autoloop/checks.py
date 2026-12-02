"""점검관 PR 검사 — 통과한 PR만 승인 요청한다.

사용법: python3 scripts/autoloop/checks.py <PR 쪽 폴더> <main 쪽 폴더> [결과 json 경로]
  1. 파이썬 컴파일 (scripts/ 전체)
  2. 설정 파일 읽기 (firm/*.yaml, agents/registry.json, ops/autoloop.json)
  3. 가짜 데이터 시험 (tests/smoke.py — 항상 main 쪽 시험 파일로 PR 쪽 코드를 시험)
  4. 백테스트: 과거 리허설을 main·PR 양쪽에서 돌려 둘 다 끝까지 도는지 확인하고 결과 차이를 기록
결과: 통과 여부와 요약을 json 으로 저장, 실패 시 종료 코드 1
"""
import json
import py_compile
import shutil
import subprocess
import sys
from pathlib import Path

import yaml


def run(cmd: list[str], cwd: Path, timeout: int = 900) -> tuple[bool, str]:
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           env={**__import__("os").environ, "PYTHONDONTWRITEBYTECODE": "1"})
        return r.returncode == 0, (r.stdout + r.stderr)[-1500:]
    except subprocess.TimeoutExpired:
        return False, f"시간 초과 ({timeout}초)"


def compile_all(d: Path) -> list[str]:
    bad = []
    for f in sorted((d / "scripts").rglob("*.py")):
        try:
            py_compile.compile(str(f), doraise=True, cfile=str(Path("/tmp") / (f.name + "c")))
        except py_compile.PyCompileError as e:
            bad.append(f"{f.relative_to(d)}: {e.msg.strip()[:200]}")
    return bad


def configs(d: Path) -> list[str]:
    bad = []
    for f in sorted((d / "firm").glob("*.yaml")):
        try:
            yaml.safe_load(f.read_text(encoding="utf-8"))
        except Exception as e:
            bad.append(f"{f.relative_to(d)}: {type(e).__name__}")
    for f in [d / "agents/registry.json", d / "ops/autoloop.json"]:
        if f.exists():
            try:
                json.loads(f.read_text(encoding="utf-8"))
            except Exception as e:
                bad.append(f"{f.relative_to(d)}: {type(e).__name__}")
    return bad


def rehearsal(d: Path) -> tuple[bool, dict | None, str]:
    work = Path(str(d) + "-rehearsal")
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(d, work, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    ok, out = run([sys.executable, "scripts/rehearsal.py"], work, timeout=900)
    s = work / "ledger/rehearsal_summary.json"
    summ = json.loads(s.read_text(encoding="utf-8")) if ok and s.exists() else None
    shutil.rmtree(work, ignore_errors=True)
    return ok, summ, out


def key_metrics(s: dict | None) -> dict:
    if not s:
        return {}
    g = s.get("gated") or {}
    return {k: g.get(k) for k in ("return_pct", "mdd_pct", "trades", "win_pct", "avg_r") if k in g} | \
        {"n_tickets": s.get("n_tickets"), "n_pass": s.get("n_pass")}


def main() -> int:
    head, base = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    out_path = Path(sys.argv[3]) if len(sys.argv) > 3 else None
    lines, ok = [], True

    bad = compile_all(head)
    ok &= not bad
    lines.append("컴파일: " + ("통과" if not bad else "실패 — " + "; ".join(bad[:5])))

    bad = configs(head)
    ok &= not bad
    lines.append("설정 파일: " + ("통과" if not bad else "실패 — " + "; ".join(bad[:5])))

    smoke = base / "tests/smoke.py"   # main 쪽 시험 파일을 쓴다 (PR 이 시험을 약하게 바꿔도 소용없게)
    if not smoke.exists():            # main 에 아직 시험 파일이 없을 때(이 루프를 처음 들일 때)만 PR 쪽 사용
        smoke = head / "tests/smoke.py"
    t_ok, t_out = run([sys.executable, str(smoke), str(head)], head, timeout=300)
    ok &= t_ok
    lines.append("가짜 데이터 시험: " + ("통과" if t_ok else "실패 — " + t_out[-400:]))

    b_ok, b_sum, b_out = rehearsal(base)
    h_ok, h_sum, h_out = rehearsal(head)
    if not b_ok:
        ok = False
        lines.append("백테스트: main 쪽 리허설이 돌지 않음 (데이터 받기 실패 가능) — 판정 불가 " + b_out[-200:])
    elif not h_ok:
        ok = False
        lines.append("백테스트: PR 쪽 리허설 실패 — " + h_out[-300:])
    else:
        mb, mh = key_metrics(b_sum), key_metrics(h_sum)
        diff = {k: (mb.get(k), mh.get(k)) for k in mb.keys() | mh.keys() if mb.get(k) != mh.get(k)}
        lines.append("백테스트: 통과 — " + ("결과 같음" if not diff else
                                       "결과 바뀜 " + ", ".join(f"{k} {a}→{b}" for k, (a, b) in sorted(diff.items()))))

    res = {"ok": bool(ok), "lines": lines}
    print("\n".join(lines))
    if out_path:
        out_path.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
