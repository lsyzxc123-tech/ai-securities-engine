"""내부자·공매도 데스크(scripts/research/insider.py) 시험 — 가짜 SEC 색인·공시·시세만 (인터넷·AI 없음).
사용법: python3 tests/research_insider_test.py
"""
import sys
import urllib.error
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "research"))
import insider as I  # noqa: E402

fails = []


def check(name, ok):
    print(("통과" if ok else "실패"), name)
    if not ok:
        fails.append(name)


IDX = """Description:           Daily Index of EDGAR Dissemination Feed by Form Type
Form Type   Company Name                                                  CIK         Date Filed  File Name
---------------------------------------------------------------------------------------------------------------------------------------------
4           ACME CORP                                                     1000001     20261120    edgar/data/1000001/0001000001-26-000001.txt
4           SMITH JOHN                                                    2000002     20261120    edgar/data/1000001/0001000001-26-000001.txt
4/A         ACME CORP                                                     1000001     20261120    edgar/data/1000001/0001000001-26-000009.txt
4           ACME CORP                                                     1000001     20261120    edgar/data/1000001/0001000001-26-000002.txt
8-K         ACME CORP                                                     1000001     20261120    edgar/data/1000001/0001000001-26-000003.txt
"""


def form4(owner, cik, title, code="P", ad="A", sh="10000", px="12.50", sym="ACME", officer="1"):
    return f"""<SEC-DOCUMENT>header<XML>
<ownershipDocument>
 <issuer><issuerCik>1000001</issuerCik><issuerName>Acme</issuerName><issuerTradingSymbol>{sym}</issuerTradingSymbol></issuer>
 <reportingOwner><reportingOwnerId><rptOwnerCik>{cik}</rptOwnerCik><rptOwnerName>{owner}</rptOwnerName></reportingOwnerId>
  <reportingOwnerRelationship><isDirector>0</isDirector><isOfficer>{officer}</isOfficer><officerTitle>{title}</officerTitle></reportingOwnerRelationship></reportingOwner>
 <nonDerivativeTable><nonDerivativeTransaction>
  <transactionDate><value>2026-11-18</value></transactionDate>
  <transactionCoding><transactionFormType>4</transactionFormType><transactionCode>{code}</transactionCode></transactionCoding>
  <transactionAmounts><transactionShares><value>{sh}</value></transactionShares><transactionPricePerShare><value>{px}</value></transactionPricePerShare>
   <transactionAcquiredDisposedCode><value>{ad}</value></transactionAcquiredDisposedCode></transactionAmounts>
 </nonDerivativeTransaction></nonDerivativeTable>
</ownershipDocument></XML></SEC-DOCUMENT>"""


# 1. 색인
items = I.parse_index(IDX)
check("색인: Form 4 만, 4/A·8-K 제외, 접수 번호로 묶음", [x["accession"] for x in items] == ["0001000001-26-000001.txt", "0001000001-26-000002.txt"])
check("색인: 한 공시의 CIK 전부 (회사·내부자)", items[0]["ciks"] == {"1000001", "2000002"})

# 2. Form 4 해석
b = I.parse_form4(form4("SMITH JOHN", "2000002", "Chief Executive Officer"))
check("장내 매수 P 1건, 금액 = 수량×단가", len(b) == 1 and b[0]["usd"] == 125000.0 and b[0]["ticker"] == "ACME")
check("CEO 직함 인식", b[0]["ceo_cfo"] is True)
check("CFO 약어 인식", I.parse_form4(form4("X", "3", "EVP &amp; CFO"))[0]["ceo_cfo"] is True)
check("이사·부사장은 CEO·CFO 아님", I.parse_form4(form4("X", "3", "SVP Sales"))[0]["ceo_cfo"] is False)
check("매도(S)는 제외", I.parse_form4(form4("X", "3", "CEO", code="S", ad="D")) == [])
check("스톡옵션 행사(M)는 제외", I.parse_form4(form4("X", "3", "CEO", code="M")) == [])
check("단가 0 제외", I.parse_form4(form4("X", "3", "CEO", px="0")) == [])
check("XML 없음 → 빈 목록", I.parse_form4("no xml") == [])

# 3. 하루 수집 (가짜 fetch)
docs = {"0001000001-26-000001.txt": form4("SMITH JOHN", "2000002", "CEO"), "0001000001-26-000002.txt": "broken"}


def fake_fetch(url, ua):
    if "daily-index" in url:
        return IDX
    return docs[url.rsplit("/", 1)[-1]]


res = I.collect_day(date(2026, 11, 20), "test test@example.com", fake_fetch)
check("하루 수집: Form 4 2건, 매수 1건", res["n_form4"] == 2 and len(res["buys"]) == 1 and res["buys"][0]["filed"] == "2026-11-20")


def holiday(url, ua):
    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)


check("색인 404 → 휴일", I.collect_day(date(2026, 11, 26), "u@x", holiday)["n_form4"] is None)
r2 = I.collect_day(date(2026, 11, 20), "u@x", fake_fetch, listed={"9999999"})
check("상장사 아닌 공시는 원문 안 받음", r2["n_fetched"] == 0 and r2["n_form4"] == 2)
tick_json = '{"fields": ["cik", "name", "ticker", "exchange"], "data": [[1000001, "Acme", "ACME", "Nasdaq"], [7, "Otc", "OTCX", "OTC"]]}'
check("상장사 목록: NYSE·Nasdaq 만", I.listed_issuers("u@x", lambda u, a: tick_json) == {"1000001"})
check("상장사 목록 실패 → 거르지 않음(빈 집합)", I.listed_issuers("u@x", holiday) == set())

# 4. 내부자 조건
rows = [
    {"ticker": "AAA", "filed": "2026-11-20", "cik": "1", "name": "a", "usd": 60000, "ceo_cfo": False},
    {"ticker": "AAA", "filed": "2026-11-19", "cik": "2", "name": "b", "usd": 60000, "ceo_cfo": False},   # 2명·$120k → 통과
    {"ticker": "BBB", "filed": "2026-11-20", "cik": "3", "name": "c", "usd": 150000, "ceo_cfo": True},   # CEO 1명·$150k → 통과
    {"ticker": "CCC", "filed": "2026-11-20", "cik": "4", "name": "d", "usd": 50000, "ceo_cfo": False},
    {"ticker": "CCC", "filed": "2026-11-20", "cik": "4", "name": "d", "usd": 90000, "ceo_cfo": False},   # 1명(같은 사람) → 탈락
    {"ticker": "DDD", "filed": "2026-11-20", "cik": "5", "name": "e", "usd": 40000, "ceo_cfo": True},    # 금액 부족 → 탈락
    {"ticker": "EEE", "filed": "2026-10-20", "cik": "6", "name": "f", "usd": 900000, "ceo_cfo": True},   # 10영업일 밖
]
sig = I.insider_signals(pd.DataFrame(rows), "2026-11-20").set_index("ticker")
check("2명 이상 + $100k → 통과", bool(sig.at["AAA", "insider_ok"]))
check("CEO·CFO 1명 + $100k → 통과", bool(sig.at["BBB", "insider_ok"]))
check("같은 사람 두 번은 1명", sig.at["CCC", "n_insiders"] == 1 and not sig.at["CCC", "insider_ok"])
check("금액 부족 → 탈락", not sig.at["DDD", "insider_ok"])
check("10영업일 밖 공시 제외", "EEE" not in sig.index)

# 5. 차트 셋업
idx = pd.bdate_range("2026-08-01", "2026-11-20")
n = len(idx)


def frame(close, vol=1_000_000):
    c = pd.Series(close, index=idx)
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": vol})


rng = np.random.default_rng(0)
up = frame(50 + np.cumsum(rng.normal(0.02, 0.4, n)))                      # 완만한 상승 + 잡음
down = frame(np.linspace(80, 50, n))                                      # 하락 (20일선 아래)
cheap = frame(np.linspace(3, 4, n))                                       # $5 미만
thin = frame(50 + np.cumsum(rng.normal(0.02, 0.4, n)), vol=1000)          # 거래대금 부족
s = "2026-11-20"
ok_up, info = I.setup_ok(up, s)
check("셋업 정보 계산", set(info) == {"close", "ma20", "rsi", "dollar_vol_m"})
check("20일선 아래 → 미통과", I.setup_ok(down, s)[0] is False)
check("$5 미만 → 미통과", I.setup_ok(cheap, s)[0] is False)
check("거래대금 부족 → 미통과", I.setup_ok(thin, s)[0] is False)
check("시세 없음 → None", I.setup_ok(None, s)[0] is None)
check("RSI 계산 범위", 0 <= I.rsi(up["Close"]) <= 100)
always_up = frame(np.linspace(40, 60, n))
check("일직선 상승은 RSI > 70 → 미통과", I.setup_ok(always_up, s)[0] is False)

# 6. 후보·점수·공매도 N/A
px = {"AAA": up, "BBB": down}
c = I.make_candidates(sig.reset_index(), px, s, short=lambda t: {"days_to_cover": None, "short_pct_float": None})
check("내부자 통과 종목만 후보 표에", set(c["ticker"]) == {"AAA", "BBB"})
check("점수 = log10(합계)+CEO+0.5×(인원−1)", c.set_index("ticker").at["BBB", "score"] == round(np.log10(150000) + 1, 3)
      and c.set_index("ticker").at["AAA", "score"] == round(np.log10(120000) + 0.5, 3))
check("공매도 못 받으면 N/A(None)", c["days_to_cover"].isna().all())

# 7. 판정
sc = pd.DataFrame({"date": [f"2026-10-{d:02d}" for d in range(1, 22)], "ex_10": [0.5] * 12 + [-0.2] * 9})
v = I.verdict(sc)
check("신호일 21일·평균 +0.20 → 기준 미충족", v["verdict"] == "기준 미충족" and v["days"] == 21)
sc2 = sc.assign(ex_10=[1.0] * 12 + [-0.3] * 9)
check("평균 ≥ +0.30·양수 12일 → 기준 충족", I.verdict(sc2)["verdict"] == "기준 충족")
check("신호일 20일 미만 → 판단 보류", I.verdict(sc.head(5))["verdict"].startswith("판단 보류"))
check("채점 없음 → 판단 보류", I.verdict(pd.DataFrame())["verdict"].startswith("판단 보류"))

# 8. 보고서
md = I.report([{"date": "2026-11-20", "n_form4": 2, "n_err": 1, "n_buys": 1}], c, v, "정상")
check("보고서: 수집·후보·N/A·비중 0", "수집" in md and "AAA" in md and "N/A" in md and "비중 0" in md)

print(f"\n실패 {len(fails)}건" if fails else "\n전부 통과")
sys.exit(1 if fails else 0)
