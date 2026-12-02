"""SEC EDGAR 공시 원본에서 '그날까지 제출된' 분기 재무 값 만들기.

- 출처: data.sec.gov companyfacts (XBRL). 값마다 제출일(filed)이 있어 그날 기준 재현이 가능하다
- 신호일 d 에는 filed ≤ d 인 값만 쓴다. 같은 기간 값이 여러 번 나오면 d 까지 나온 것 중 가장 최근 제출본
- 10-Q 현금흐름은 연초 누계라서, 같은 시작일의 누계끼리 빼서 분기 값을 만든다 (4분기 = 연간 − 9개월 누계)
- 결과 형식은 features.statements() 와 같은 칸 (값 계산은 features.py 의 함수를 그대로 쓴다)
- 요청 이름표(User-Agent)는 비밀값 SEC_USER_AGENT 에서만 읽는다 (코드에 쓰지 않음)
"""
import json
import os
import time
import urllib.request

import pandas as pd

import features as F

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
FORMS = {"10-Q", "10-K", "10-Q/A", "10-K/A"}

# 항목 → us-gaap 태그 후보 (앞쪽 우선, 빠진 분기는 뒤쪽 태그로 채움)
TAGS = {
    "rev": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
            "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"],
    "gp": ["GrossProfit"],
    "cogs": ["CostOfRevenue", "CostOfGoodsAndServicesSold"],
    "op": ["OperatingIncomeLoss"],
    "ni": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "eps": ["EarningsPerShareDiluted", "EarningsPerShareBasic"],
    "da": ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
           "DepreciationAmortizationAndAccretionNet", "Depreciation"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
    # 시점 값 (재무상태표)
    "ltd": ["LongTermDebt"],
    "ltd_nc": ["LongTermDebtNoncurrent"],
    "ltd_c": ["LongTermDebtCurrent"],
    "std": ["ShortTermBorrowings", "CommercialPaper"],
    "cash": ["CashCashEquivalentsAndShortTermInvestments", "CashAndCashEquivalentsAtCarryingValue"],
    "sti": ["ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    "shares": ["CommonStockSharesOutstanding"],
    "equity": ["StockholdersEquity"],
}
DEI_SHARES = "EntityCommonStockSharesOutstanding"
# 분기 길이(일): 보통 13주(약 91일), 52·53주 회계연도는 12주(84일)·14주(98일)·16주(112일) 분기도 있음 (COST·PEP 등)
# 6개월(약 182일) 누계와는 겹치지 않게 75~120일
Q_LO, Q_HI = 75, 120
SPLIT_EDGE_DAYS = 3   # 표지 주식 수 기준일이 분할일 ±3일 안이면 분할 전·후 기준이 불확실 → 빈칸
INSTANT = {"ltd", "ltd_nc", "ltd_c", "std", "cash", "sti", "shares", "equity"}


def _get(url: str) -> dict:
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not ua:
        raise RuntimeError("SEC_USER_AGENT 비밀값 없음 — SEC 요청에는 이름표가 필요")
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "identity"})
    for i in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except Exception:
            if i == 3:
                raise
            time.sleep(2 ** (i + 1))
    return {}


def cik_map() -> dict[str, int]:
    data = _get(TICKERS_URL)
    return {v["ticker"].upper().replace(".", "-"): int(v["cik_str"]) for v in data.values()}


def fetch_facts(cik: int) -> pd.DataFrame:
    """companyfacts → 표 (tag, unit, start, end, val, filed, form, accn). us-gaap + dei 표지 주식 수."""
    js = _get(FACTS_URL.format(cik=cik))
    rows = []
    facts = js.get("facts", {}) or {}
    for ns, wanted in (("us-gaap", {t for v in TAGS.values() for t in v}), ("dei", {DEI_SHARES})):
        for tag, body in (facts.get(ns, {}) or {}).items():
            if tag not in wanted:
                continue
            for unit, items in body.get("units", {}).items():
                for it in items:
                    if it.get("form") not in FORMS:
                        continue
                    rows.append({"tag": tag, "unit": unit, "start": it.get("start"), "end": it["end"],
                                 "val": it["val"], "filed": it["filed"], "form": it["form"], "accn": it.get("accn")})
    time.sleep(0.15)   # SEC 초당 10회 제한
    df = pd.DataFrame(rows, columns=["tag", "unit", "start", "end", "val", "filed", "form", "accn"])
    for c in ("start", "end", "filed"):
        df[c] = pd.to_datetime(df[c], errors="coerce")
    return df


def dei_shares(facts: pd.DataFrame, asof: pd.Timestamp) -> pd.DataFrame:
    """보고서 표지의 발행 주식 수 (주식 종류가 여럿이면 같은 보고서·같은 날짜 값을 합침). 칸: end, val, filed."""
    f = facts[(facts["tag"] == DEI_SHARES) & (facts["filed"] <= asof)]
    if f.empty:
        return pd.DataFrame(columns=["end", "val", "filed"])
    g = f.groupby(["accn", "end"], dropna=False).agg(val=("val", "sum"), filed=("filed", "max")).reset_index()
    return g.sort_values("filed").groupby("end").tail(1)[["end", "val", "filed"]]


def gaap_shares(facts: pd.DataFrame, asof: pd.Timestamp) -> pd.DataFrame:
    """재무상태표 발행 주식 수 (분기 말 기준). 칸: end, val, filed."""
    f = facts[(facts["tag"] == "CommonStockSharesOutstanding") & (facts["filed"] <= asof)]
    if f.empty:
        return pd.DataFrame(columns=["end", "val", "filed"])
    unit = f["unit"].value_counts().index[0]
    return _latest(f[f["unit"] == unit], ["end"])[["end", "val", "filed"]]


def split_adjust(tbl: pd.DataFrame, splits: pd.Series | None, asof: pd.Timestamp, kind: str) -> pd.Series:
    """주식 수를 asof 시점 주식 기준으로 바꾼다 (주가 분할 정보와 같은 출처: yfinance splits).

    값마다 '분할 전 기준인지'를 정한다. 분할 전 기준이면 그 분할 비율을 곱한다. 불확실하면 NaN(빈칸).
      - 표지 주식 수(kind='dei'): 기준일 end 가 분할일보다 앞이면 분할 전, 뒤면 분할 후, ±3일 안이면 불확실
      - 재무상태표(kind='gaap'): 분기 말 end 가 분할일 이후면 분할 후. 분할 전에 제출됐으면 분할 전.
        분기 말은 분할 전인데 제출은 분할 후면 (나중 보고서에서 소급 수정됐는지 알 수 없어) 불확실
    """
    s = pd.Series(tbl["val"].astype(float).values, index=pd.to_datetime(tbl["end"].values))
    if splits is None or splits.empty or s.empty:
        return s
    sp = splits[(splits.index <= asof) & (splits > 0) & (splits != 1.0)]
    if sp.empty:
        return s
    out = []
    for (end, val), filed in zip(s.items(), pd.to_datetime(tbl["filed"].values)):
        fac, unsure = 1.0, False
        for sd, ratio in sp.items():
            if kind == "dei":
                if abs((end - sd).days) <= SPLIT_EDGE_DAYS:
                    unsure = True
                elif end < sd:
                    fac *= ratio
            else:
                if end >= sd:
                    continue
                if filed < sd:
                    fac *= ratio
                else:
                    unsure = True
        out.append(float("nan") if unsure else val * fac)
    return pd.Series(out, index=s.index)


def _latest(df: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    return df.sort_values("filed").groupby(keys, dropna=False).tail(1)


def _contiguous(s: pd.Series, lo: int, hi: int) -> pd.Series:
    """최신 분기부터 끊김 없이 이어지는 분기만 남긴다 (at(s,4) 가 정확히 1년 전이 되도록)."""
    s = s.sort_index(ascending=False)
    keep = [0]
    for i in range(1, len(s)):
        gap = (s.index[keep[-1]] - s.index[i]).days
        if lo <= gap <= hi:
            keep.append(i)
        elif gap < lo:
            continue
        else:
            break
    return s.iloc[keep] if len(s) else s


def quarterly(df: pd.DataFrame) -> pd.Series:
    """기간 값(손익·현금흐름) → 분기 값 Series (분기 말일 내림차순)."""
    if df.empty:
        return pd.Series(dtype=float)
    d = _latest(df.dropna(subset=["start"]), ["start", "end"]).copy()
    d["days"] = (d["end"] - d["start"]).dt.days
    q = {}
    for r in d[(d["days"] >= Q_LO) & (d["days"] <= Q_HI)].itertuples():
        q[r.end] = float(r.val)
    for _, g in d.groupby("start"):            # 같은 시작일 누계끼리 빼기
        g = g.sort_values("end")
        ends, vals = list(g["end"]), list(g["val"])
        for i in range(1, len(ends)):
            gap = (ends[i] - ends[i - 1]).days
            if Q_LO <= gap <= Q_HI and ends[i] not in q:
                q[ends[i]] = float(vals[i]) - float(vals[i - 1])
    s = pd.Series(q, dtype=float)
    return _contiguous(s, Q_LO, Q_HI)


def instant(df: pd.DataFrame) -> pd.Series:
    if df.empty:
        return pd.Series(dtype=float)
    d = _latest(df, ["end"])
    s = pd.Series(d["val"].astype(float).values, index=d["end"])
    return _contiguous(s, Q_LO, Q_HI)


def series(facts: pd.DataFrame, key: str, asof: pd.Timestamp) -> pd.Series | None:
    """항목 key 의 분기 Series (asof 까지 제출된 값만). 태그 후보를 우선순위대로 합친다."""
    f = facts[facts["filed"] <= asof]
    out = None
    for tag in TAGS[key]:
        sub = f[f["tag"] == tag]
        if sub.empty:
            continue
        unit = sub["unit"].value_counts().index[0]
        sub = sub[sub["unit"] == unit]
        s = instant(sub) if key in INSTANT else quarterly(sub)
        out = s if out is None else out.combine_first(s)
    if out is None or out.empty:
        return None
    return _contiguous(out, Q_LO, Q_HI).sort_index(ascending=False)


def _add(a: pd.Series | None, b: pd.Series | None) -> pd.Series | None:
    if a is None:
        return b
    if b is None:
        return a
    return a.add(b, fill_value=0).sort_index(ascending=False)


def statements_asof(facts: pd.DataFrame, asof: pd.Timestamp, splits: pd.Series | None = None) -> dict:
    """features.statements() 와 같은 칸, 같은 계산. 입력만 '그날까지 제출된 공시'.
    주식 수는 분할 보정 (split_adjust). 보정이 불확실한 값은 빈칸 → share_chg_yoy·pb 도 빈칸."""
    out = dict.fromkeys(F.STMT_COLS)
    S = {k: series(facts, k, asof) for k in TAGS}
    rev, op, ni, eps = S["rev"], S["op"], S["ni"], S["eps"]
    gp = S["gp"]
    if gp is None and rev is not None and S["cogs"] is not None:
        gp = rev.sub(S["cogs"]).dropna().sort_index(ascending=False)
    ebitda = op.add(S["da"]).dropna().sort_index(ascending=False) if op is not None and S["da"] is not None else None
    debt = S["ltd"] if S["ltd"] is not None else _add(S["ltd_nc"], S["ltd_c"])
    debt = _add(debt, S["std"]) if debt is not None else None
    cash = S["cash"]
    if cash is not None and S["sti"] is not None and "CashCashEquivalentsAndShortTermInvestments" not in set(
            facts.loc[facts["filed"] <= asof, "tag"]):
        cash = _add(cash, S["sti"])
    # 주식 수: 재무상태표 값과 보고서 표지 값 중 이어진 분기가 더 많은 쪽 (1년 전 비교에 5분기 필요)
    cands = []
    for kind, tbl in (("gaap", gaap_shares(facts, asof)), ("dei", dei_shares(facts, asof))):
        if len(tbl):
            adj = split_adjust(tbl, splits, asof, kind)
            adj = _contiguous(adj, Q_LO, Q_HI).sort_index(ascending=False)
            cands.append(adj)
    # 이어진 분기가 더 많은 쪽 (같으면 재무상태표 값)
    shares = max(cands, key=len) if cands else None
    fcf = S["ocf"].sub(S["capex"]).dropna().sort_index(ascending=False) \
        if S["ocf"] is not None and S["capex"] is not None else None
    ocf = S["ocf"]

    out["rev_yoy"], out["eps_yoy"] = F.growth(rev), F.growth(eps)
    gm0, gm4 = F.div(F.at(gp, 0), F.at(rev, 0)), F.div(F.at(gp, 4), F.at(rev, 4))
    om0, om4 = F.div(F.at(op, 0), F.at(rev, 0)), F.div(F.at(op, 4), F.at(rev, 4))
    out["gross_margin"], out["op_margin"] = gm0, om0
    out["gm_chg_yoy"] = gm0 - gm4 if gm0 is not None and gm4 is not None else None
    out["om_chg_yoy"] = om0 - om4 if om0 is not None and om4 is not None else None
    out["fcf_margin"] = F.div(F.ttm(fcf), F.ttm(rev))
    ni_ttm = F.ttm(ni)
    out["cash_conv"] = F.div(F.ttm(ocf), ni_ttm, 1.0) if ni_ttm and ni_ttm > 0 else None
    e_ttm = F.ttm(ebitda)
    if e_ttm and e_ttm > 0 and F.at(debt, 0) is not None:
        out["net_debt_ebitda"] = (F.at(debt, 0) - (F.at(cash, 0) or 0.0)) / e_ttm
    sh0, sh4 = F.at(shares, 0), F.at(shares, 4)
    out["share_chg_yoy"] = (sh0 / sh4 - 1) * 100 if sh0 and sh4 else None
    if rev is not None and len(rev) and pd.notna(rev.iloc[0]):
        out["last_report"] = pd.Timestamp(rev.index[0]).strftime("%Y-%m-%d")
    # pe·pb 재구성용 (특징표에는 안 들어감)
    out["_eps_ttm"] = F.ttm(eps)
    eq, sh = F.at(S["equity"], 0), sh0
    out["_bvps"] = eq / sh if eq is not None and sh else None
    out["_max_filed"] = str(facts.loc[facts["filed"] <= asof, "filed"].max().date()) \
        if (facts["filed"] <= asof).any() else None
    return out
