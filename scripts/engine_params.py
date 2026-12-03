"""비공개 저장소의 값을 실행 때 읽는다 (공개 엔진 코드에는 값을 두지 않는다).

- 읽는 곳: 현재 폴더 기준 `firm/engine_params.yaml` (평가 기준 숫자), `firm/gate_rules.yaml` (리스크 규칙).
- 못 읽으면 (파일 없음·깨짐·키 없음) 기본값으로 돌지 않는다. 메시지를 남기고 종료 코드 78 로 멈춘다.
  → 그날 그 실행은 건너뛰고, 워크플로 실패 알림이 간다 (notify.py failure).
"""
import sys
from pathlib import Path

import yaml

PARAMS = Path("firm/engine_params.yaml")
RULES = Path("firm/gate_rules.yaml")
EXIT_CODE = 78


def _stop(why: str):
    print(f"[engine_params] 비공개 값을 못 읽음 ({why}) → 기본값으로 돌지 않고 이번 실행을 건너뜀", file=sys.stderr)
    raise SystemExit(EXIT_CODE)


def _load(path: Path):
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as e:
        _stop(f"{path}: {type(e).__name__}")
    if not isinstance(data, dict):
        _stop(f"{path}: 형식이 다름")
    return data


def _pick(data: dict, keys: tuple, path: Path):
    cur = data
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            _stop(f"{path}: 키 없음")
        cur = cur[k]
    if isinstance(cur, bool) or not isinstance(cur, (int, float)):
        _stop(f"{path}: 숫자가 아님")
    return cur


def param(*keys: str):
    """firm/engine_params.yaml 의 숫자 하나."""
    return _pick(_load(PARAMS), keys, PARAMS)


def rule(*keys: str):
    """firm/gate_rules.yaml 의 숫자 하나 (예: rule("risk", "stop_atr"))."""
    return _pick(_load(RULES), keys, RULES)
