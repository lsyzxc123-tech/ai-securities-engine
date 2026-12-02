"""섀도 애널리스트 실패가 정규 결과를 막지 않는지 (2026-11-08). 사용법: python3 tests/analyst_shadow_test.py"""
import json, os, shutil, sys, tempfile
from pathlib import Path
import pandas as pd
REPO = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(REPO / "scripts"))
def run(fail_ids):
    w = Path(tempfile.mkdtemp()); os.chdir(w)
    shutil.copytree(REPO / "firm", w / "firm"); shutil.copytree(REPO / "agents", w / "agents")
    (w / "desk/features").mkdir(parents=True)
    pd.DataFrame({"ticker": ["AAPL", "MSFT", "NVDA", "AMZN", "META", "TSLA"], "close": 1}).to_csv(w / "desk/features/2026-11-09.csv", index=False)
    import importlib, analysts as A; importlib.reload(A)
    def fake(model, system, user, mt, job, cap):
        if job.split(":")[1] in fail_ids:
            from llm import TruncatedResponse; raise TruncatedResponse("잘림")
        return json.dumps({"picks": [{"ticker": "AAPL", "score": 80, "reason": "x"}, {"ticker": "MSFT", "score": 60, "reason": "y"}]})
    A.call = fake
    code = 0
    try: A.main()
    except SystemExit as e: code = e.code
    return code, (w / "desk/agents/2026-11-09.csv").exists(), (w / "desk/candidates/2026-11-09-analyst-desk.csv").exists(), (w / "ledger/analyst_missing.csv").read_text() if (w / "ledger/analyst_missing.csv").exists() else ""
a = run({"fundamental-v1"}); print("섀도 실패:", a); assert a[0] in (0, None) and a[1] and a[2] and "fundamental-v1" in a[3]
b = run({"value-v1"}); print("정규 실패:", b); assert b[0] == 1 and not b[1] and not b[2]
c = run(set()); print("모두 성공:", c); assert c[1] and c[2] and c[3] == ""
# JSON 형식이 깨진 답변: 한 번 다시 물어서 성공하면 정상 저장, 두 번 다 깨지면 실패 (2026-11-11)
def run_bad(n_bad):
    w = Path(tempfile.mkdtemp()); os.chdir(w)
    shutil.copytree(REPO / "firm", w / "firm"); shutil.copytree(REPO / "agents", w / "agents")
    (w / "desk/features").mkdir(parents=True)
    pd.DataFrame({"ticker": ["AAPL", "MSFT"], "close": 1}).to_csv(w / "desk/features/2026-11-10.csv", index=False)
    import importlib, analysts as A; importlib.reload(A)
    calls = {}
    def fake(model, system, user, mt, job, cap):
        calls[job] = calls.get(job, 0) + 1
        if job == "analyst:value-v1" and calls[job] <= n_bad:
            return '{"picks": [{"ticker": "AAPL", "score": 80, "reason": "PER "낮음" 이라서"}]}'
        return json.dumps({"picks": [{"ticker": "AAPL", "score": 80, "reason": "x"}]})
    A.call = fake
    code = 0
    try: A.main()
    except SystemExit as e: code = e.code
    return code, (w / "desk/agents/2026-11-10.csv").exists(), calls
d = run_bad(1); print("JSON 1번 깨짐:", d); assert d[0] in (0, None) and d[1] and d[2]["analyst:value-v1"] == 2 and d[2]["analyst:momentum-v1"] == 1
e = run_bad(2); print("JSON 2번 깨짐:", e); assert e[0] == 1 and not e[1] and e[2]["analyst:value-v1"] == 2
print("OK")
