"""[0] 실행 전 점검 — 하나라도 실패하면 AI 호출 없이 중단.

1. 학습 마감: 구간 시작일 ≥ 모델 학습 마감 달의 다음 달 1일
2. 평가 기준 문서가 커밋되어 있고, 그 뒤로 바뀌지 않았는지
3. 1회 사용 잠금: 이 구간(또는 겹치는 구간)이 이미 쓰였으면 중단
"""
import subprocess

import pandas as pd
import yaml

from replay.common import (CRITERIA_DOC, CUTOFFS, END, LIMITS, REGISTRY, REPLAY_ID, START, code_hash,
                           now_utc, read_json, sha_file, write_json)


class CheckFailed(RuntimeError):
    pass


def analyst_model() -> str:
    return yaml.safe_load(LIMITS.read_text(encoding="utf-8"))["ai"]["analyst_model"]


def check_cutoff(model: str, start: pd.Timestamp = START, cutoffs_path=CUTOFFS) -> dict:
    table = yaml.safe_load(cutoffs_path.read_text(encoding="utf-8")) or {}
    if model not in table:
        raise CheckFailed(f"모델 {model} 의 학습 마감이 {cutoffs_path} 에 없음 — 실행하지 않음")
    raw = str(table[model]["training_data_cutoff"])   # 'YYYY-MM'
    cut = pd.Period(raw, freq="M")
    first_ok = (cut + 1).start_time.normalize()
    if start < first_ok:
        raise CheckFailed(f"구간 시작 {start.date()} 이 학습 마감({raw}) 이후 첫날 {first_ok.date()} 보다 빠름")
    return {"model": model, "training_data_cutoff": raw, "first_allowed_day": str(first_ok.date()),
            "window_start": str(start.date()), "margin_days": int((start - first_ok).days)}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()


def check_criteria_doc() -> dict:
    if not CRITERIA_DOC.exists():
        raise CheckFailed(f"평가 기준 문서 {CRITERIA_DOC} 없음")
    log = git("log", "--format=%H %cI", "--", str(CRITERIA_DOC)).splitlines()
    if not log:
        raise CheckFailed("평가 기준 문서가 커밋되지 않음")
    first_hash, first_time = log[-1].split(" ", 1)
    if len(log) > 1:
        raise CheckFailed(f"평가 기준 문서가 고정 후 {len(log) - 1}번 바뀜 — 고정 문서는 고치지 않는 규칙")
    if git("status", "--porcelain", "--", str(CRITERIA_DOC)):
        raise CheckFailed("평가 기준 문서에 커밋 안 된 변경이 있음")
    return {"commit": first_hash, "committed_at": first_time, "sha256": sha_file(CRITERIA_DOC)}


def overlaps(a0, a1, b0, b1) -> bool:
    return pd.Timestamp(a0) <= pd.Timestamp(b1) and pd.Timestamp(b0) <= pd.Timestamp(a1)


def registry_ok() -> dict | None:
    """잠금 없이 확인만: 겹치는 사용 기록이 있으면 중단. 이 재현이 잠금 후 제출 전이면(같은 코드) 이어서 허용."""
    reg = read_json(REGISTRY, {"used": []})
    ch = code_hash()
    for u in reg["used"]:
        if not overlaps(u["start"], u["end"], START, END):
            continue
        if u["id"] != REPLAY_ID:
            raise CheckFailed(f"구간이 이미 사용된 {u['id']} 와 겹침 — 실행 금지")
        if u["status"] not in ("locked", "prepare_failed"):
            raise CheckFailed(f"{REPLAY_ID} 는 이미 '{u['status']}' 단계 — 준비 단계 재실행 금지 (collect/score 만 가능)")
        if u["code_hash"] != ch:
            raise CheckFailed("잠금 후 제출 전 재실행은 같은 코드일 때만 허용 — 코드가 바뀜")
        return u
    return None


def lock(model_info: dict, doc_info: dict) -> dict:
    """잠금 등록 (prepare 조건·제출 준비가 모두 통과한 뒤에만 호출). 이미 있으면 같은 코드일 때만 이어서."""
    reg = read_json(REGISTRY, {"note": "과거 재현에 쓴 구간 — 겹치는 구간은 다시 쓰지 않는다", "used": []})
    ch = code_hash()
    for u in reg["used"]:
        if not overlaps(u["start"], u["end"], START, END):
            continue
        if u["id"] != REPLAY_ID:
            raise CheckFailed(f"구간이 이미 사용된 {u['id']} 와 겹침 — 실행 금지")
        if u["status"] not in ("locked", "prepare_failed"):
            raise CheckFailed(f"{REPLAY_ID} 는 이미 '{u['status']}' 단계 — 준비 단계 재실행 금지 (collect/score 만 가능)")
        if u["code_hash"] != ch:
            raise CheckFailed("판단 제출 전 재실행은 같은 코드일 때만 허용 — 코드가 바뀜")
        u["resumed_at"] = u.get("resumed_at", []) + [now_utc()]
        write_json(REGISTRY, reg)
        return u
    entry = {"id": REPLAY_ID, "start": str(START.date()), "end": str(END.date()), "status": "locked",
             "locked_at": now_utc(), "code_hash": ch, "model": model_info, "criteria_doc": doc_info}
    reg["used"].append(entry)
    write_json(REGISTRY, reg)
    return entry


def set_status(status: str, **extra) -> None:
    reg = read_json(REGISTRY, {"used": []})
    for u in reg["used"]:
        if u["id"] == REPLAY_ID:
            u["status"] = status
            u[f"{status}_at"] = now_utc()
            u.update(extra)
    write_json(REGISTRY, reg)


def status() -> str | None:
    for u in read_json(REGISTRY, {"used": []})["used"]:
        if u["id"] == REPLAY_ID:
            return u["status"]
    return None


def run(do_lock: bool = False) -> None:
    """[0] 점검 (잠금 안 함). do_lock=True 는 [1]·제출 준비가 모두 통과한 뒤의 잠금 단계."""
    m = check_cutoff(analyst_model())
    print(f"학습 마감 확인 통과: {m}")
    d = check_criteria_doc()
    print(f"평가 기준 문서 확인 통과: {d['commit'][:8]} ({d['committed_at']})")
    u = registry_ok()
    print("사용 기록 확인 통과: " + ("새 구간 (아직 잠금 없음)" if u is None else f"잠금 후 제출 전 이어서 ({u['status']})"))
    if do_lock:
        e = lock(m, d)
        print(f"1회 사용 잠금: {e['id']} 상태={e['status']}")
