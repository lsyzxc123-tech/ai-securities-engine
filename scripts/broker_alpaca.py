"""Alpaca 페이퍼 주문 연결 — 현금 매수만 (신용 매수·공매도 금지).

아직 어디에서도 부르지 않는다 (firm/gate_rules.yaml mode: shadow). 페이퍼 단계로 넘어갈 때 이 모듈만 통해 주문한다.

안전장치 2겹
  1) 계좌 설정: 연결할 때마다 max_margin_multiplier="1"(신용 없음), no_shorting=true(공매도 없음)로 맞추고,
     다시 읽어 확인. 확인이 안 되면 그날은 주문하지 않는다.
  2) 주문 검사: (이번 매수 금액 + 아직 체결 안 된 매수 주문 금액) > 현금(cash) 이면 거부.
     buying_power(신용 포함 매수 가능 금액)는 쓰지 않는다. 현금이 0 이하(=이미 빚)여도 거부.

필요한 비밀값: APCA_API_KEY_ID, APCA_API_SECRET_KEY  (페이퍼 주소만 쓴다)
"""
import json
import os
import urllib.request

PAPER_URL = "https://paper-api.alpaca.markets"


class Refused(Exception):
    """안전 규칙 때문에 주문·연결을 거부함 (사유는 메시지)."""


class Client:
    def __init__(self, key: str | None = None, secret: str | None = None, base: str = PAPER_URL):
        if base != PAPER_URL:
            raise Refused("페이퍼 주소만 허용")
        self.base = base
        self.h = {"APCA-API-KEY-ID": key or os.environ["APCA_API_KEY_ID"],
                  "APCA-API-SECRET-KEY": secret or os.environ["APCA_API_SECRET_KEY"],
                  "Content-Type": "application/json"}

    def req(self, method: str, path: str, body: dict | None = None, params: str = ""):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path + params, data=data, headers=self.h, method=method)
        with urllib.request.urlopen(r, timeout=20) as f:
            return json.loads(f.read() or b"null")


# ---------- 1) 계좌 설정: 신용·공매도 끄기 ----------
def cash_only_problems(cfg: dict, acct: dict) -> list[str]:
    p = []
    if str(cfg.get("max_margin_multiplier")) != "1":
        p.append(f"신용 배수 {cfg.get('max_margin_multiplier')} (1이어야 함)")
    if cfg.get("no_shorting") is not True:
        p.append("공매도 허용됨")
    if str(acct.get("multiplier", "1")) != "1":
        p.append(f"계좌 배수 {acct.get('multiplier')} (설정 반영 전일 수 있음)")
    if acct.get("trading_blocked") or acct.get("account_blocked"):
        p.append("계좌 거래 차단 상태")
    return p


def ensure_cash_only(c: Client) -> None:
    """신용·공매도를 끄고 확인. 확인 안 되면 Refused (그날 주문 안 함)."""
    cfg = c.req("GET", "/v2/account/configurations")
    if str(cfg.get("max_margin_multiplier")) != "1" or cfg.get("no_shorting") is not True:
        c.req("PATCH", "/v2/account/configurations", {"max_margin_multiplier": "1", "no_shorting": True})
        cfg = c.req("GET", "/v2/account/configurations")
    p = cash_only_problems(cfg, c.req("GET", "/v2/account"))
    if p:
        raise Refused("현금 전용 계좌 확인 실패: " + ", ".join(p))


# ---------- 2) 주문 검사: 현금 넘으면 거부 ----------
def pending_buy_usd(orders: list[dict]) -> float:
    """아직 체결 안 된 매수 주문이 쓸 금액. 금액을 알 수 없는 주문(수량 기준 시장가 등)이 있으면 거부."""
    tot = 0.0
    for o in orders:
        if o.get("side") != "buy":
            continue
        filled = float(o.get("filled_qty") or 0)
        if o.get("notional"):
            tot += float(o["notional"]) - filled * float(o.get("filled_avg_price") or 0)
        elif o.get("limit_price"):
            tot += (float(o["qty"]) - filled) * float(o["limit_price"])
        else:
            raise Refused(f"금액을 알 수 없는 미체결 매수 주문 {o.get('symbol')} — 확인 전 신규 주문 중단")
    return tot


def check_cash(order_usd: float, cash: float, pending_usd: float) -> None:
    if cash <= 0:
        raise Refused(f"현금 {cash:,.2f} ≤ 0 (빚 상태) — 매수 금지")
    if order_usd + pending_usd > cash:
        raise Refused(f"주문 {order_usd:,.2f} + 미체결 매수 {pending_usd:,.2f} > 현금 {cash:,.2f}")


def buy_limit(c: Client, symbol: str, qty: int, limit_price: float, client_order_id: str | None = None) -> dict:
    """현금 범위 안의 지정가 매수만 (정수 수량, 당일 유효). 시장가 매수는 금액이 확정되지 않아 지원하지 않음."""
    if qty <= 0 or limit_price <= 0:
        raise Refused("수량·가격은 0보다 커야 함")
    ensure_cash_only(c)
    acct = c.req("GET", "/v2/account")
    pend = pending_buy_usd(c.req("GET", "/v2/orders", params="?status=open&limit=500"))
    check_cash(qty * limit_price, float(acct["cash"]), pend)
    body = {"symbol": symbol, "qty": str(qty), "side": "buy", "type": "limit",
            "time_in_force": "day", "limit_price": f"{limit_price:.2f}"}
    if client_order_id:
        body["client_order_id"] = client_order_id
    return c.req("POST", "/v2/orders", body)
