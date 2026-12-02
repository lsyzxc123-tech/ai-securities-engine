"""Alpaca 현금 전용 안전장치 시험 — 가짜 응답만 쓰고 인터넷·실제 계좌는 건드리지 않는다.

사용법: python3 tests/broker_test.py   (실패하면 종료 코드 1)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import broker_alpaca as B  # noqa: E402


class Fake(B.Client):
    def __init__(self, cfg, acct, orders=()):
        self.cfg, self.acct, self.orders, self.sent, self.patched = dict(cfg), dict(acct), list(orders), [], []

    def req(self, method, path, body=None, params=""):
        if path == "/v2/account/configurations":
            if method == "PATCH":
                self.patched.append(body)
                self.cfg.update(body)
            return self.cfg
        if path == "/v2/account":
            return self.acct
        if path == "/v2/orders" and method == "GET":
            return self.orders
        if path == "/v2/orders" and method == "POST":
            self.sent.append(body)
            return {"id": "x", **body}
        raise AssertionError(path)


OK_CFG = {"max_margin_multiplier": "1", "no_shorting": True}
ACCT = {"cash": "10000", "buying_power": "40000", "multiplier": "1"}
fails = []


def case(name, fn, refused):
    try:
        fn()
        got = False
    except B.Refused:
        got = True
    ok = got == refused
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


# 현금 안이면 주문 나감
f = Fake(OK_CFG, ACCT)
case("현금 안 주문 허용", lambda: B.buy_limit(f, "AAPL", 10, 100.0), False)
assert len(f.sent) == 1 and f.sent[0]["type"] == "limit"
# buying_power(신용)는 넉넉해도 현금 넘으면 거부
f = Fake(OK_CFG, ACCT)
case("현금 초과 거부 (buying_power 무시)", lambda: B.buy_limit(f, "AAPL", 200, 100.0), True)
assert not f.sent
# 미체결 매수까지 합쳐 현금 넘으면 거부
f = Fake(OK_CFG, ACCT, [{"side": "buy", "symbol": "MSFT", "qty": "20", "limit_price": "300", "filled_qty": "0"}])
case("미체결 매수 합산 초과 거부", lambda: B.buy_limit(f, "AAPL", 50, 100.0), True)
# 금액 모르는 미체결 매수(시장가 수량) 있으면 거부
f = Fake(OK_CFG, ACCT, [{"side": "buy", "symbol": "MSFT", "qty": "5", "type": "market", "filled_qty": "0"}])
case("금액 모르는 미체결 매수 거부", lambda: B.buy_limit(f, "AAPL", 1, 100.0), True)
# 현금 마이너스(빚)면 거부
f = Fake(OK_CFG, {**ACCT, "cash": "-50"})
case("현금 음수 거부", lambda: B.buy_limit(f, "AAPL", 1, 1.0), True)
# 설정이 신용 4배·공매도 허용이면 자동으로 끄고 진행
f = Fake({"max_margin_multiplier": "4", "no_shorting": False}, ACCT)
case("신용·공매도 자동 끄기 후 허용", lambda: B.buy_limit(f, "AAPL", 1, 100.0), False)
assert f.patched == [{"max_margin_multiplier": "1", "no_shorting": True}]
# 설정이 안 바뀌면(계좌 배수 그대로 2) 주문 안 함
f = Fake(OK_CFG, {**ACCT, "multiplier": "2"})
case("계좌 배수 1 아님 → 거부", lambda: B.buy_limit(f, "AAPL", 1, 100.0), True)
# 실전 주소 금지
case("실전 주소 거부", lambda: B.Client("k", "s", "https://api.alpaca.markets"), True)

print("모두 통과" if not fails else f"실패 {len(fails)}개: {fails}")
sys.exit(1 if fails else 0)
