"""과거 재현 공통 설정 — docs/과거재현_평가기준.md (2026-11-06 고정) 를 따른다.

실전 파일(desk/, ledger/)은 읽기만 하고 쓰지 않는다. 결과는 OUT 폴더와 ops/replay_registry.json 에만 쓴다.
"""
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

REPLAY_ID = "2026-07-01_2026-11-04"
START = pd.Timestamp("2026-07-01")
END = pd.Timestamp("2026-11-04")
CUTOFF_HHMM_UTC = (23, 30)          # 실전 애널리스트 실행 시각 (score.yml cron 23:30 UTC)
COST_CAP_USD = 1.00
MAX_INVALID_DAYS = 9                 # 89일의 10%
CRITERIA_DOC = Path("docs/과거재현_평가기준.md")
CUTOFFS = Path("firm/model_cutoffs.yaml")
LIMITS = Path("firm/limits.yaml")
REGISTRY = Path("ops/replay_registry.json")
OUT = Path("replay") / REPLAY_ID
SNAP = OUT / "snapshots"
STATE = OUT / "state.json"
MANIFEST = OUT / "manifest.json"
USAGE = OUT / "api_usage.csv"
REPORT = Path("reports") / f"과거재현_{REPLAY_ID}.md"

# Haiku 5.5 배치 가격 (USD / 100만 토큰, 프롬프트 10만 토큰 이하, 일반 가격의 50%)
BATCH_PRICE = {"claude-haiku-5-5": (0.05, 0.25)}

# 코드 해시에 넣는 파일 (재현 결과에 영향을 주는 것 전부)
HASHED = ["scripts/replay/*.py", "scripts/features.py", "scripts/analysts.py", "scripts/llm.py",
          "scripts/score.py", "scripts/random_baseline.py", "firm/limits.yaml", "firm/model_cutoffs.yaml",
          "agents/registry.json", "agents/*.md", str(CRITERIA_DOC)]


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def code_hash() -> str:
    h = hashlib.sha256()
    for pat in HASHED:
        for p in sorted(Path(".").glob(pat)):
            h.update(str(p).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def read_json(p: Path, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def write_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def cutoff_ts(d: pd.Timestamp) -> pd.Timestamp:
    """신호일 d 에 쓸 수 있는 정보의 마지막 시각 (UTC)."""
    return pd.Timestamp(d.year, d.month, d.day, *CUTOFF_HHMM_UTC, tz="UTC")


def tg(text: str) -> None:
    """텔레그램 알림. 실패해도 작업을 막지 않는다."""
    try:
        import notify
        notify.send(text)
        print("텔레그램 전송")
    except Exception as e:
        print(f"텔레그램 생략 ({type(e).__name__}: {e})")
