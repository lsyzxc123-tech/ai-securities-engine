"""Alpaca 과거 뉴스 — 종목별 뉴스 제목을 작성 시각과 함께 받아 둔다.

실전(yfinance tk.news)은 '지금' 최신 제목만 주므로 과거 재조회가 안 된다. 그래서 출처가 다르다 (평가 기준 9절 #2).
신호일 d 에는 작성 시각(created_at) ≤ d 23:30 UTC 인 제목 중 최신 3개만 쓴다 (실전과 같은 개수·길이 120자).
"""
import json
import os
import time
import urllib.parse
import urllib.request

import pandas as pd

URL = "https://data.alpaca.markets/v1beta1/news"


def _get(params: dict) -> dict:
    h = {"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"], "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]}
    req = urllib.request.Request(URL + "?" + urllib.parse.urlencode(params), headers=h)
    for i in range(5):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except Exception as e:
            if i == 4:
                raise
            time.sleep(2 ** (i + 1) if "429" not in str(e) else 30)
    return {}


def fetch(ticker: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """[start, end) 사이 그 종목 태그가 붙은 뉴스 (created_at, headline)."""
    rows, token = [], None
    while True:
        p = {"symbols": ticker, "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 50, "sort": "desc", "include_content": "false"}
        if token:
            p["page_token"] = token
        js = _get(p)
        for n in js.get("news", []):
            if n.get("headline"):
                rows.append({"created_at": n["created_at"], "headline": str(n["headline"])})
        token = js.get("next_page_token")
        time.sleep(0.35)   # 분당 200회 제한 안쪽
        if not token:
            break
    df = pd.DataFrame(rows, columns=["created_at", "headline"])
    df["created_at"] = pd.to_datetime(df["created_at"], utc=True, errors="coerce")
    return df.dropna().drop_duplicates().sort_values("created_at", ascending=False)


def asof(df: pd.DataFrame, cutoff: pd.Timestamp, n: int = 3) -> list[str]:
    sub = df[df["created_at"] <= cutoff].sort_values("created_at", ascending=False).head(n)
    return [h[:120] for h in sub["headline"]]
