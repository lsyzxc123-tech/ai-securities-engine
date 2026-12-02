"""진단: Alpaca 페이퍼 계정 조회 (읽기 전용, 수동 실행 전용) — 2026-11-12 사용자 승인.

하는 일: 페이퍼 계정의 신용(마진) 관련 값 5개만 읽어서 출력한다.
  GET /v2/account                 → multiplier, buying_power, cash, shorting_enabled
  GET /v2/account/configurations  → max_margin_multiplier

안전 규칙
  - GET 만 보낸다. 설정 변경·주문·취소(PATCH/POST/DELETE)는 이 파일에 없다.
  - 페이퍼 주소만 쓴다.
  - scripts/broker_alpaca.py 를 부르지 않는다 (그쪽 ensure_cash_only 는 계좌 설정을 바꾼다).
  - 출력은 아래 FIELDS 의 값뿐이다. 계좌 번호·키·응답 원문은 출력하지 않는다.

필요한 비밀값: APCA_API_KEY_ID, APCA_API_SECRET_KEY (GitHub Secrets)
"""
import json
import os
import sys
import urllib.error
import urllib.request

PAPER_URL = "https://paper-api.alpaca.markets"
ACCOUNT_FIELDS = ["multiplier", "buying_power", "cash", "shorting_enabled"]
CONFIG_FIELDS = ["max_margin_multiplier"]


def get(path: str) -> dict:
    """GET 전용. 다른 방식은 보낼 수 없다."""
    r = urllib.request.Request(PAPER_URL + path, method="GET", headers={
        "APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"],
        "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]})
    with urllib.request.urlopen(r, timeout=20) as f:
        return json.loads(f.read())


def report(acct: dict, cfg: dict) -> list[str]:
    """출력할 줄. 허용된 5개 값만 고른다 (없는 값은 '없음')."""
    out = [f"{k}: {acct.get(k, '없음')}" for k in ACCOUNT_FIELDS]
    out += [f"{k}: {cfg.get(k, '없음')}" for k in CONFIG_FIELDS]
    return out


def main() -> int:
    if not os.environ.get("APCA_API_KEY_ID") or not os.environ.get("APCA_API_SECRET_KEY"):
        print("Alpaca 키(APCA_API_KEY_ID, APCA_API_SECRET_KEY)가 Secrets 에 없음 — 조회 못 함")
        return 1
    try:
        acct, cfg = get("/v2/account"), get("/v2/account/configurations")
    except urllib.error.HTTPError as e:
        print(f"조회 실패: HTTP {e.code} (401·403 이면 키가 페이퍼 계정용이 아니거나 만료)")
        return 1
    except urllib.error.URLError as e:
        print(f"조회 실패: 연결 오류 ({type(e.reason).__name__})")
        return 1
    print("Alpaca 페이퍼 계정 (읽기만 함, 바꾼 것 없음)")
    for line in report(acct, cfg):
        print("  " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
