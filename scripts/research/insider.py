"""내부자·공매도 데스크 (E, 신규 부서 — 섀도, 비중 0). 사전 등록 research/prereg/R-019-1.md (결과 전 고정).

하는 일 (AI 호출 없음, 비용 $0)
  1. SEC EDGAR 일별 색인에서 Form 4 를 찾아 장내 매수(거래 코드 P)만 모은다 (공시일별 캐시, 한 번 받은 날은 다시 안 받음)
  2. 최근 N영업일: 내부자 수 문턱 이상 또는 CEO·CFO 매수 + 합계 금액 문턱 이상 → '내부자 조건'
  3. 야후 일봉으로 차트 셋업(종가 > 이동평균, RSI·주가·거래대금 문턱) → 둘 다 맞으면 후보
     (문턱 숫자는 사전 등록 원문, 실행 값은 비공개 firm/engine_params.yaml `research.insider`)
  4. 공매도(days to cover·유통주식 대비 공매도 비율)는 기록만 (못 받으면 N/A)
  5. 후보를 기존 부서와 같은 채점(scripts/score.py 함수)으로 채점, 판정 문구는 사전 등록 3절
게이트·장부·desk/ 는 건드리지 않는다. 결과: data/research/insider/, docs/research/내부자데스크_현황.md

SEC 접속 규칙: 초당 10회 이하, User-Agent 에 연락처. 환경 변수 SEC_USER_AGENT (저장소 변수, 사용자가 정함)가 없으면 수집하지 않는다.
사용법: python scripts/research/insider.py [--save] [--max-days 3]   (처음 조회 기간 동안은 수집이 짧아 신호가 덜 나옴)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

OUT = Path("data/research/insider")
FILINGS = OUT / "filings"                 # 공시일별 장내 매수 기록 (YYYY-MM-DD.json)
CANDS = OUT / "candidates.csv"
SCORES = OUT / "scores.csv"
REPORT = Path("docs/research/내부자데스크_현황.md")
IDX_URL = "https://www.sec.gov/Archives/edgar/daily-index/{y}/QTR{q}/form.{d}.idx"
DOC_URL = "https://www.sec.gov/Archives/{path}"
TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
WORKERS = 8
DEPT = "insider-desk"

# ── R-019-1 (고정) — 문턱·판정 숫자는 비공개 firm/engine_params.yaml `research.insider` (사전 등록 원문 그대로) ──
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_params as EP  # noqa: E402  (못 읽으면 실행을 멈춤)


def _p(key: str):
    return EP.param("research", "insider", key)


LOOKBACK_BDAYS = _p("lookback_bdays")
MIN_INSIDERS, MIN_TOTAL_USD = _p("min_insiders"), _p("min_total_usd")
MIN_PRICE, MIN_DOLLAR_VOL_M, MAX_RSI, MA_DAYS = _p("min_price"), _p("min_dollar_vol_m"), _p("max_rsi"), _p("ma_days")
MIN_SIGNAL_DAYS, MIN_EX10, MIN_POS_DAYS = _p("min_signal_days"), _p("min_ex10"), _p("min_pos_days")
CEO_CFO = re.compile(r"\b(CEO|CFO)\b|chief\s+(executive|financial)", re.I)
REQ_GAP = 0.12                            # 초당 10회 미만


# ───────────── SEC 받기 ─────────────
_lock = threading.Lock()
_next = [0.0]


def get(url: str, ua: str) -> str:
    """SEC 요청 (여러 스레드가 같이 써도 전체 초당 10회 미만이 되게 시작 시각을 나눠 줌)."""
    with _lock:
        now = time.time()
        start = max(now, _next[0])
        _next[0] = start + REQ_GAP
    if start > now:
        time.sleep(start - now)
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def listed_issuers(ua: str, fetch=get) -> set[str]:
    """뉴욕증권거래소·나스닥 상장사 CIK (장외·펀드 공시는 받지 않아 요청 수를 줄임). 실패하면 빈 집합 = 거르지 않음."""
    try:
        d = json.loads(fetch(TICKERS_URL, ua))
        f = d["fields"]
        ci, ei = f.index("cik"), f.index("exchange")
        return {str(int(r[ci])) for r in d["data"] if str(r[ei]) in ("NYSE", "Nasdaq")}
    except Exception as ex:  # noqa: BLE001
        print(f"상장사 목록 못 받음 — 거르지 않고 전부 받음 ({type(ex).__name__})")
        return set()


def parse_index(text: str) -> list[dict]:
    """form.idx → Form 4 목록 (접수 번호로 묶음, 그 공시에 나온 CIK 전부). 4/A 제외."""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        m = re.match(r"^(\S+)\s+(.+?)\s+(\d+)\s+(\d{8}|\d{4}-\d{2}-\d{2})\s+(edgar/\S+)\s*$", line)
        if not m or m.group(1) != "4":
            continue
        path = m.group(5)
        acc = path.rsplit("/", 1)[-1]
        it = out.setdefault(acc, {"path": path, "accession": acc, "ciks": set()})
        it["ciks"].add(str(int(m.group(3))))
    return list(out.values())


def _t(el, path: str) -> str | None:
    x = el.find(path)
    return x.text.strip() if x is not None and x.text else None


def _flag(v: str | None) -> bool:
    return str(v or "").strip().lower() in ("1", "true")


def parse_form4(text: str) -> list[dict]:
    """공시 원문(.txt) 안의 ownershipDocument XML → 장내 매수(P, 취득) 거래 목록."""
    m = re.search(r"<ownershipDocument>.*?</ownershipDocument>", text, re.S)
    if not m:
        return []
    try:
        doc = ET.fromstring(m.group(0))
    except ET.ParseError:
        return []
    sym = (_t(doc, "issuer/issuerTradingSymbol") or "").upper().replace(".", "-")
    owners = []
    for ro in doc.findall("reportingOwner"):
        rel = ro.find("reportingOwnerRelationship")
        title = (_t(rel, "officerTitle") if rel is not None else None) or ""
        owners.append({"name": _t(ro, "reportingOwnerId/rptOwnerName") or "", "cik": _t(ro, "reportingOwnerId/rptOwnerCik") or "",
                       "officer": _flag(_t(rel, "isOfficer")) if rel is not None else False,
                       "director": _flag(_t(rel, "isDirector")) if rel is not None else False,
                       "title": title, "ceo_cfo": bool(CEO_CFO.search(title))})
    out = []
    for tx in doc.findall("nonDerivativeTable/nonDerivativeTransaction"):
        if _t(tx, "transactionCoding/transactionCode") != "P" or _t(tx, "transactionAmounts/transactionAcquiredDisposedCode/value") != "A":
            continue
        try:
            sh = float(_t(tx, "transactionAmounts/transactionShares/value") or "nan")
            px = float(_t(tx, "transactionAmounts/transactionPricePerShare/value") or "nan")
        except ValueError:
            continue
        if not (sh > 0 and px > 0) or not sym:
            continue
        for o in owners or [{"name": "", "cik": "", "officer": False, "director": False, "title": "", "ceo_cfo": False}]:
            out.append({"ticker": sym, "tx_date": _t(tx, "transactionDate/value"), "shares": sh, "price": px,
                        "usd": round(sh * px / max(len(owners), 1), 2), **{k: o[k] for k in ("name", "cik", "officer", "director", "title", "ceo_cfo")}})
    return out


def collect_day(d: date, ua: str, fetch=get, listed: set[str] | None = None) -> dict:
    """하루 공시 수집 → {"date", "n_form4", "n_fetched", "n_err", "buys": [...]}. 휴일(색인 없음)은 n_form4=None.
    listed 가 있으면 상장사(NYSE·Nasdaq) CIK 가 들어 있는 공시만 원문을 받는다."""
    q = (d.month - 1) // 3 + 1
    try:
        idx = fetch(IDX_URL.format(y=d.year, q=q, d=d.strftime("%Y%m%d")), ua)
    except urllib.error.HTTPError as ex:
        if ex.code == 404:   # 휴일·주말은 색인 파일이 없음
            return {"date": d.isoformat(), "n_form4": None, "n_err": 0, "buys": [], "note": "색인 없음 (휴일)"}
        raise                # 403 등 (접속 규칙 위반·차단) → 실행 실패로 알림
    items = parse_index(idx)
    want = [it for it in items if not listed or it["ciks"] & listed]

    def one(it):
        try:
            return [{**b, "filed": d.isoformat(), "accession": it["accession"]} for b in parse_form4(fetch(DOC_URL.format(path=it["path"]), ua))], 0
        except Exception:  # noqa: BLE001 — 한 건 실패는 세고 넘어감
            return [], 1

    buys, err = [], 0
    with ThreadPoolExecutor(WORKERS) as ex:
        for b, e in ex.map(one, want):
            buys += b
            err += e
    return {"date": d.isoformat(), "n_form4": len(items), "n_fetched": len(want), "n_err": err, "buys": buys}


# ───────────── 신호 ─────────────
def insider_signals(buys: pd.DataFrame, s: str) -> pd.DataFrame:
    """신호일 s 포함 최근 10영업일 공시의 종목별 내부자 조건."""
    if buys.empty:
        return pd.DataFrame(columns=["ticker", "n_insiders", "total_usd", "ceo_cfo", "insider_ok"])
    start = (pd.Timestamp(s) - pd.offsets.BDay(LOOKBACK_BDAYS - 1)).strftime("%Y-%m-%d")
    w = buys[(buys["filed"] >= start) & (buys["filed"] <= s)]
    if w.empty:
        return pd.DataFrame(columns=["ticker", "n_insiders", "total_usd", "ceo_cfo", "insider_ok"])
    who = w["cik"].where(w["cik"].astype(str) != "", w["name"])
    g = w.assign(who=who).groupby("ticker").agg(n_insiders=("who", "nunique"), total_usd=("usd", "sum"), ceo_cfo=("ceo_cfo", "any"))
    g["insider_ok"] = ((g["n_insiders"] >= MIN_INSIDERS) | g["ceo_cfo"]) & (g["total_usd"] >= MIN_TOTAL_USD)
    return g.reset_index()


def rsi(close: pd.Series, n: int = 14) -> float:
    d = close.diff().dropna()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up.iloc[-1] / dn.iloc[-1] if dn.iloc[-1] > 0 else math.inf
    return 100 - 100 / (1 + rs)


def setup_ok(df: pd.DataFrame | None, s: str) -> tuple[bool | None, dict]:
    """차트 셋업 (신호일 종가까지). 시세 부족이면 None."""
    if df is None:
        return None, {}
    x = df[df.index <= pd.Timestamp(s)]
    if len(x) < max(MA_DAYS, 15) + 1:
        return None, {}
    c = x["Close"]
    info = {"close": round(float(c.iloc[-1]), 2), "ma20": round(float(c.iloc[-MA_DAYS:].mean()), 2), "rsi": round(rsi(c), 1),
            "dollar_vol_m": round(float((c * x["Volume"]).iloc[-MA_DAYS:].mean() / 1e6), 1)}
    ok = info["close"] > info["ma20"] and info["rsi"] <= MAX_RSI and info["close"] >= MIN_PRICE and info["dollar_vol_m"] >= MIN_DOLLAR_VOL_M
    return ok, info


def score_of(total_usd: float, ceo_cfo: bool, n: int) -> float:
    return round(math.log10(max(total_usd, 1)) + (1 if ceo_cfo else 0) + 0.5 * min(max(n - 1, 0), 3), 3)


def short_info(ticker: str) -> dict:
    try:
        import yfinance as yf
        i = yf.Ticker(ticker).info or {}
        return {"days_to_cover": i.get("shortRatio"), "short_pct_float": i.get("shortPercentOfFloat")}
    except Exception:  # noqa: BLE001 — 무료 소스 실패는 N/A
        return {"days_to_cover": None, "short_pct_float": None}


def make_candidates(sig: pd.DataFrame, px: dict, s: str, short=short_info) -> pd.DataFrame:
    rows = []
    for r in sig[sig["insider_ok"]].itertuples():
        ok, info = setup_ok(px.get(r.ticker), s)
        sh = short(r.ticker) if ok else {"days_to_cover": None, "short_pct_float": None}
        rows.append({"date": s, "dept": DEPT, "ticker": r.ticker, "score": score_of(r.total_usd, r.ceo_cfo, r.n_insiders),
                     "n_insiders": int(r.n_insiders), "total_usd": round(float(r.total_usd)), "ceo_cfo": bool(r.ceo_cfo),
                     "setup": ok, **info, **sh})
    return pd.DataFrame(rows)


# ───────────── 판정 ─────────────
def verdict(scores: pd.DataFrame) -> dict:
    """사전 등록 3절: 신호일 단위 ex_10 평균."""
    s = scores.dropna(subset=["ex_10"]) if not scores.empty and "ex_10" in scores else pd.DataFrame()
    if s.empty:
        return {"days": 0, "picks": 0, "verdict": "판단 보류 (신호일 0/20)"}
    by = s.groupby("date")["ex_10"].mean()
    out = {"days": int(len(by)), "picks": int(len(s)), "ex10_day_mean": round(float(by.mean()), 3), "pos_days": int((by > 0).sum())}
    if len(by) < MIN_SIGNAL_DAYS:
        out["verdict"] = f"판단 보류 (신호일 {len(by)}/{MIN_SIGNAL_DAYS})"
    elif out["ex10_day_mean"] >= MIN_EX10 and out["pos_days"] >= MIN_POS_DAYS:
        out["verdict"] = "기준 충족"
    else:
        out["verdict"] = "기준 미충족"
    return out


def load_buys() -> pd.DataFrame:
    rows = []
    for p in sorted(FILINGS.glob("*.json")):
        rows += json.loads(p.read_text(encoding="utf-8")).get("buys", [])
    return pd.DataFrame(rows)


def run_log() -> list[dict]:
    out = []
    for p in sorted(FILINGS.glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        out.append({k: d.get(k) for k in ("date", "n_form4", "n_err")} | {"n_buys": len(d.get("buys", []))})
    return out


def report(log: list[dict], cands: pd.DataFrame, v: dict, status: str) -> str:
    L = ["# 내부자·공매도 데스크 현황 (섀도, 비중 0)", "",
         "> 사전 등록 `research/prereg/R-019-1.md` · 도구 `scripts/research/insider.py` · AI 호출 없음, $0. 게이트·장부에 안 들어감.", "",
         f"- 상태: {status}", f"- 판정 (사전 등록 3절): **{v['verdict']}**"
         + (f" — 신호일 {v['days']}일·후보 {v['picks']}건, ex_10 신호일 평균 {v.get('ex10_day_mean', 0):+.2f}%p, 양수 {v.get('pos_days', 0)}일" if v["days"] else ""),
         "", "## 수집 (공시일별)", "", "| 공시일 | Form 4 | 실패 | 장내 매수 |", "|---|---|---|---|"]
    for r in log[-15:]:
        L.append(f"| {r['date']} | {'휴일' if r['n_form4'] is None else r['n_form4']} | {r['n_err']} | {r['n_buys']} |")
    L += ["", "## 최근 후보 (내부자 조건 통과 종목 — 셋업 통과 = 후보)", "",
          "| 신호일 | 종목 | 점수 | 내부자 | 합계 $ | CEO·CFO | 셋업 | 종가/20일선 | RSI | 거래대금 $M | days to cover | 공매도/유통 |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    na = lambda x, f="{}": "N/A" if x is None or (isinstance(x, float) and math.isnan(x)) else f.format(x)
    for r in (cands.tail(20).itertuples() if not cands.empty else []):
        L.append(f"| {r.date} | {r.ticker} | {r.score} | {r.n_insiders} | {r.total_usd:,} | {'예' if r.ceo_cfo else ''} | "
                 f"{'통과' if r.setup is True else ('자료 없음' if r.setup is None or (isinstance(r.setup, float)) else '미통과')} | "
                 f"{na(getattr(r, 'close', None))}/{na(getattr(r, 'ma20', None))} | {na(getattr(r, 'rsi', None))} | {na(getattr(r, 'dollar_vol_m', None))} | "
                 f"{na(getattr(r, 'days_to_cover', None))} | {na(getattr(r, 'short_pct_float', None), '{:.1%}')} |")
    L += ["", "- 공매도 값은 야후 무료 정보(약 2주 지연). 신호 조건에 쓰지 않고 기록만. 못 받으면 N/A", ""]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--max-days", type=int, default=3, help="한 번에 새로 받을 최대 공시일 수 (하루 약 1~3분)")
    a = ap.parse_args(argv)
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    FILINGS.mkdir(parents=True, exist_ok=True)
    status = "정상"
    if not ua or "@" not in ua:
        status = "수집 안 함 — 저장소 변수 SEC_USER_AGENT(이름 + 연락처 이메일)가 없음. SEC 접속 규칙상 필요"
        print(status)
    else:
        today = datetime.now(ZoneInfo("America/New_York")).date()
        done = {p.stem for p in FILINGS.glob("*.json")}
        days = [d.date() for d in pd.bdate_range(today - timedelta(days=LOOKBACK_BDAYS * 2), today - timedelta(days=1))]
        todo = [d for d in days if d.isoformat() not in done][-a.max_days:]
        listed = listed_issuers(ua) if todo else set()
        for d in todo:
            res = collect_day(d, ua, listed=listed)
            print(f"{d}: Form 4 {res['n_form4']} (받음 {res.get('n_fetched')}), 실패 {res['n_err']}, 장내 매수 {len(res['buys'])}")
            (FILINGS / f"{d.isoformat()}.json").write_text(json.dumps(res, ensure_ascii=False) + "\n", encoding="utf-8")
    buys = load_buys()
    log = run_log()
    s = max((r["date"] for r in log if r["n_form4"]), default=None)
    cands = pd.read_csv(CANDS) if CANDS.exists() else pd.DataFrame()
    if s and (cands.empty or s not in set(cands["date"].astype(str))):
        sig = insider_signals(buys, s)
        tick = sorted(sig.loc[sig["insider_ok"], "ticker"]) if not sig.empty else []
        px = {}
        if tick:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import run as RUN   # 같은 시세 받기 (실제 가격, auto_adjust=False)
            px, _ = RUN.fetch(tick, start=(pd.Timestamp(s) - pd.Timedelta(days=120)).strftime("%Y-%m-%d"))
        new = make_candidates(sig, px, s)
        print(f"신호일 {s}: 내부자 조건 {len(tick)}종목, 셋업 통과 {int((new['setup'] == True).sum()) if not new.empty else 0}종목")  # noqa: E712
        if not new.empty:
            cands = pd.concat([cands, new], ignore_index=True)
    picks = cands[cands["setup"] == True] if not cands.empty else pd.DataFrame()  # noqa: E712
    scores = pd.DataFrame()
    if not picks.empty:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import score as SC   # 기존 부서와 같은 채점 함수
        p = picks[["date", "dept", "ticker", "score"]].copy()
        p["date"] = pd.to_datetime(p["date"])
        opens, closes = SC.download(sorted(set(p["ticker"])) + [SC.BENCH], p["date"].min() - pd.Timedelta(days=5))
        scores = SC.score(p, opens, closes)
    v = verdict(scores)
    md = report(log, cands, v, status)
    print(md)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(md + "\n")
    if a.save:
        if not cands.empty:
            cands.to_csv(CANDS, index=False)
        if not scores.empty:
            scores.to_csv(SCORES, index=False)
        REPORT.write_text(md, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
