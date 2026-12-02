"""Time Machine B — 부서 규칙 코드(swing-lab / chart-rules)를 읽기 전용으로 불러 과거 셋업 발동일을 찾는다.

부서 저장소는 워크플로가 depts/ 아래에 받아 온다 (읽기 전용 토큰). 여기서는 부서 코드를 고치지 않고 함수만 불러 쓴다.
  - swing-lab   : common.add_indicators · earnings_ok · entry_mask + config.yaml 의 rules
  - chart-rules : chart-ai conditions.indicators · signals 의 pullback / squeeze_breakout
규칙이 결정적이지 않은 셋업(AI 판단 부서, 유니버스 순위가 필요한 rs_rebound, 조건 이름 없음)과 부서 코드가 없는 실행은 N/A.
"""
import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

DEPTS = Path("depts")
RULE_DEPTS = ("swing-lab", "chart-rules")
CHART_OK = ("pullback", "squeeze_breakout")   # 종목 혼자서 판정되는 조건만
FIELDS = ["Open", "High", "Low", "Close", "Volume"]
_mods: dict = {}


def load_module(name: str, path: Path):
    if name not in _mods:
        if not path.exists():
            _mods[name] = None
        else:
            spec = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            _mods[name] = mod
    return _mods[name]


def chart_conditions(root: Path = DEPTS) -> dict:
    """chart-ai results/candidates.csv → {(날짜, 종목): 조건 이름들 ('|' 로 이음, 이름순)}. 파일이 없으면 빈 dict."""
    f = root / "chart-ai" / "results" / "candidates.csv"
    if not f.exists():
        return {}
    df = pd.read_csv(f, usecols=lambda c: c in ("date", "ticker", "condition"))
    if not {"date", "ticker", "condition"} <= set(df.columns):
        return {}
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    out: dict = {}
    for r in df.dropna().itertuples():
        out.setdefault((r.date, str(r.ticker).upper()), set()).add(str(r.condition))
    return {k: "|".join(sorted(v)) for k, v in out.items()}


def earnings_cache(root: Path = DEPTS) -> dict | None:
    """swing-lab data/earnings.csv (부서가 이미 쓰는 실적일 캐시) → {종목: 정렬된 날짜 목록}. 없으면 None."""
    f = root / "swing-lab" / "data" / "earnings.csv"
    if not f.exists():
        return None
    df = pd.read_csv(f, dtype=str).dropna(subset=["date"])
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    return {t: sorted(g["date"].dropna()) for t, g in df.groupby("ticker")}


def setup_of(sig: dict, conds: dict) -> tuple[list[str] | None, str]:
    """신호의 셋업 열쇠 목록 (예: ['swing-lab'], ['chart-rules:pullback']) 또는 (None, N/A 이유)."""
    depts = [d.strip() for d in str(sig.get("depts") or "").split(",") if d.strip()]
    if not depts:
        return None, "N/A: 부서 정보 없음"
    ai = [d for d in depts if d not in RULE_DEPTS]
    if ai:
        return None, f"N/A: AI 판단이 들어간 셋업 ({', '.join(ai)}) — 규칙으로 재현 불가"
    keys = []
    for d in depts:
        if d == "swing-lab":
            keys.append("swing-lab")
            continue
        cond = conds.get((sig["signal_date"], sig["ticker"]))
        if cond is None:
            return None, "N/A: chart-rules 조건 이름을 찾지 못함"
        use = [c for c in cond.split("|") if c in CHART_OK]   # 같은 날 여러 조건이면 종목 혼자 판정되는 조건만 (하나라도 발동한 날)
        if not use:
            return None, f"N/A: chart-rules {cond} 는 유니버스 전체 순위가 필요 — 과거 구성 종목을 재현할 수 없음"
        keys.append("chart-rules:" + "|".join(use))
    return keys, ""


def adjusted(df: pd.DataFrame) -> pd.DataFrame | None:
    """실제 가격 일봉 + Adj Close → 수정주가 일봉 (부서와 같은 기준). Adj Close 가 없으면 None."""
    if "Adj Close" not in df:
        return None
    f = (df["Adj Close"] / df["Close"]).replace([np.inf, -np.inf], np.nan)
    out = pd.DataFrame({c: df[c] * f for c in ("Open", "High", "Low", "Close")})
    out["Volume"] = df["Volume"]
    return out.dropna()


def panel(frames: dict, tickers: list[str]) -> dict:
    """{필드: 날짜×종목 표} — 부서 지표 함수가 받는 모양."""
    return {k: pd.DataFrame({t: frames[t][k] for t in tickers}).sort_index() for k in FIELDS}


def mask_for(key: str, frames: dict, tickers: list[str], spy_close: pd.Series, earnings: dict | None, root: Path = DEPTS):
    """셋업 열쇠 하나의 발동 표(날짜×종목 bool) 또는 (None, 이유). 부서 코드를 그대로 호출한다."""
    p = panel(frames, tickers)
    c = p["Close"]
    if key == "swing-lab":
        sl = load_module("tm_swing_common", root / "swing-lab" / "common.py")
        cfg = root / "swing-lab" / "config.yaml"
        if sl is None or not cfg.exists():
            return None, "N/A: swing-lab 코드를 받아 오지 못함"
        r = yaml.safe_load(cfg.read_text(encoding="utf-8"))["rules"]
        ind = sl.add_indicators(p, spy_close.reindex(c.index).ffill(), [r["exit_sma"]])
        if earnings is not None:   # 백테스트와 같은 실적 제외 규칙 (부서 캐시의 과거 실적일)
            e = {t: np.array(earnings.get(t, []), dtype="datetime64[D]") for t in tickers}
            ind["earn_ok"] = sl.earnings_ok(c.index, c.columns, e, r)
        return sl.entry_mask(c, ind, r).fillna(False).astype(bool), ""
    if key.startswith("chart-rules:"):
        ch = load_module("tm_chart_conditions", root / "chart-ai" / "conditions.py")
        if ch is None:
            return None, "N/A: chart-ai 코드를 받아 오지 못함"
        sigs = ch.signals(ch.indicators(p, spy_close), c)
        out = None
        for name in key.split(":", 1)[1].split("|"):   # 여러 조건이면 하나라도 발동한 날
            m = sigs[name][0].fillna(False).astype(bool)
            out = m if out is None else (out | m)
        return out, ""
    return None, f"N/A: 모르는 셋업 {key}"


def combined_mask(keys: list[str], frames: dict, tickers: list[str], spy_close: pd.Series, earnings: dict | None, root: Path = DEPTS):
    """여러 규칙 부서가 같이 낸 신호는 모든 조건이 같은 날 발동한 날만."""
    out = None
    for k in keys:
        m, why = mask_for(k, frames, tickers, spy_close, earnings, root)
        if m is None:
            return None, why
        out = m if out is None else (out & m.reindex_like(out).fillna(False))
    return out, ""
