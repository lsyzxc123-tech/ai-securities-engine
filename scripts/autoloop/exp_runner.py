"""실험 코드 실행기 — 진행기가 인터넷을 막은 별도 프로세스로 부른다 (research.run_sandboxed).

사용법 (직접 쓰지 않음):
  exp_runner.py run    <실험ID> <데이터.pkl> <window.json> <variants.json> <결과.json>
  exp_runner.py shadow <실험ID> <데이터.pkl> <섀도폴더>
  exp_runner.py metrics <실험ID> <섀도폴더> <결과.json>
"""
import importlib.util
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoloop import datasets  # noqa: E402


def load_experiment(exp: str):
    f = Path("research/experiments") / exp / "experiment.py"
    sys.path.insert(0, str(f.parent))
    spec = importlib.util.spec_from_file_location(f"exp_{exp.replace('-', '_')}", f)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    mode, exp = sys.argv[1], sys.argv[2]
    mod = load_experiment(exp)
    if mode == "run":
        data = datasets.load(Path(sys.argv[3]))
        window, variants = json.loads(sys.argv[4]), json.loads(sys.argv[5])
        res = mod.run(data, window, variants)
        res = {str(v): {str(k): float(x) for k, x in m.items()} for v, m in res.items()}
        Path(sys.argv[6]).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    elif mode == "shadow":
        mod.shadow_daily(datasets.load(Path(sys.argv[3])), Path(sys.argv[4]))
    elif mode == "metrics":
        m = mod.shadow_metrics(Path(sys.argv[3]))
        Path(sys.argv[4]).write_text(json.dumps({str(k): float(v) for k, v in m.items()}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
