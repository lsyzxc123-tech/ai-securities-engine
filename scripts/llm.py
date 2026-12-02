"""Claude 호출 공용 함수 — 하루 호출 상한(비용 킬스위치)과 토큰 사용량 기록."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

USAGE = Path("ledger/api_usage.csv")


class BudgetExceeded(Exception):
    pass


def calls_today() -> int:
    if not USAGE.exists():
        return 0
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return sum(1 for line in USAGE.read_text(encoding="utf-8").splitlines()[1:] if line.startswith(today))


def log_usage(job: str, model: str, tin: int, tout: int) -> None:
    USAGE.parent.mkdir(parents=True, exist_ok=True)
    new = not USAGE.exists()
    with USAGE.open("a", encoding="utf-8") as f:
        if new:
            f.write("timestamp_utc,job,model,input_tokens,output_tokens\n")
        f.write(f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M},{job},{model},{tin},{tout}\n")


class TruncatedResponse(RuntimeError):
    """AI 답변이 max_tokens 에서 끊김."""


def call(model: str, system: str, user: str, max_tokens: int, job: str, daily_cap: int) -> str:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("ANTHROPIC_API_KEY 없음")
    if calls_today() >= daily_cap:
        raise BudgetExceeded(f"오늘 API 호출 상한 {daily_cap}회 도달")
    import anthropic
    client = anthropic.Anthropic(api_key=key)
    msg = client.messages.create(model=model, max_tokens=max_tokens, system=system,
                                 messages=[{"role": "user", "content": user}])
    log_usage(job, model, msg.usage.input_tokens, msg.usage.output_tokens)
    if getattr(msg, "stop_reason", None) == "max_tokens":
        # 답변이 출력 상한에서 잘림 → 내용이 불완전하므로 실패로 처리 (비용은 이미 기록됨)
        print(f"::warning::{job}: AI 답변이 출력 상한 {max_tokens}토큰에서 잘림 (stop_reason=max_tokens) — 실패 처리")
        raise TruncatedResponse(f"{job}: 답변이 출력 상한 {max_tokens}토큰에서 잘림")
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


def parse_json(text: str) -> dict:
    t = text.replace("```json", "").replace("```", "").strip()
    return json.loads(t[t.find("{"): t.rfind("}") + 1])
