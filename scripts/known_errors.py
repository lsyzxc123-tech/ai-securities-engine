"""알려진 운영 오류 거래 목록 (따로 표시·기록된 매수가 그대로 쓰기).

거래 내역(종목·가격)은 공개 코드에 적지 않고 비공개 저장소의 data/known_entry_errors.json 에서 읽는다 (2026-12-02 공개 엔진 분리).
형식: {"<거래 id>": {"entry": <장부에 기록된 매수가 또는 null>, "note": "<표시 문구>"}, ...}
파일이 없으면 빈 목록 (표시·고정 없음).
"""
import json
from pathlib import Path

NAME = "data/known_entry_errors.json"


def load() -> dict:
    for base in (Path("."), Path(__file__).resolve().parents[1]):
        p = base / NAME
        if p.exists():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                return d if isinstance(d, dict) else {}
            except Exception as ex:  # noqa: BLE001 — 깨진 파일을 조용히 넘기지 않는다
                raise RuntimeError(f"{NAME} 읽기 실패: {type(ex).__name__}") from ex
    return {}


def flags() -> dict:
    """거래 id → 표시 문구."""
    return {k: (v or {}).get("note") or "알려진 오류" for k, v in load().items()}


def anchors() -> dict:
    """거래 id → 장부에 기록된 매수가 (연구 도구가 그대로 씀)."""
    return {k: float(v["entry"]) for k, v in load().items() if (v or {}).get("entry") is not None}
