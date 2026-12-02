"""일봉 Time Machine — 핵심 계산 (읽기 전용, AI 호출 없음, 순수 numpy/pandas).

참고·출처: Jakeschincariol/day-trader-skill 의 trader-timemachine 절차 (MIT License, Copyright (c) 원저작자).
  몬테카를로 경로 + 과거 동일 셋업 재실행으로 "목표 먼저 / 손절 먼저" 확률을 적는 아이디어를 참고했다.
  코드는 이 저장소의 게이트 규칙에 맞춰 새로 작성했다 (원본 코드 복사 없음).

원칙 (docs/research/타임머신_방법.md 에 고정)
  - 게이트 판정·거부권·채점 기준에 영향 0. 게이트(scripts/gate.py)는 import 해서 읽기만 한다.
  - 예측은 신호일까지의 일봉만 쓴다. seed 는 신호 id 로 정해 기록한다 (재현 가능).
  - 체결 계산기(simulate) 하나를 몬테카를로·과거 셋업 재실행·실제 결과(가상)에 모두 쓴다.
    같은 날 손절·목표 둘 다 닿으면 손절, 둘째 날부터 갭으로 손절가 아래에서 시작하면 시가 체결.
  - 확인할 수 없는 값은 None (N/A). 추정·보간 없음.
"""
import hashlib
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gate as G  # noqa: E402  (읽기 전용)

VERSION = 2            # 2: target_R·drift 0 버전 추가, 과거 재계산의 미래 참조 차단 강화 (2026-11-13)
N_PATHS = 10_000
SAMPLE_BARS = 250      # 표본: 신호일까지 최근 250 거래일
BLOCK = 5              # 블록 부트스트랩 블록 길이 (거래일)
MAX_HORIZON = 30       # 경로 길이 상한 (거래일)
ATR_N = 14
BASE_SEED = 20261113
MIN_STARTS = 20        # 쓸 수 있는 블록 시작점이 이보다 적으면 N/A
MIN_EARN_BARS = 4      # 과거 실적 반응 봉이 이보다 적으면 '실적 포함' 버전 N/A
LOW_SAMPLE_N = 20      # 과거 셋업 발동이 이보다 적으면 low_sample
HIST_YEARS = 3
KIND = {0: "neither", 1: "target", 2: "stop"}
KIND_KO = {"target": "목표 도달", "stop": "손절", "neither": "미도달", "no_entry": "진입 안 함"}


def seed_for(sig_id: str) -> int:
    return int(hashlib.sha256(f"{BASE_SEED}|{sig_id}".encode()).hexdigest()[:8], 16)


def atr_series(df: pd.DataFrame, n: int = ATR_N) -> pd.Series:
    """날짜별 ATR. 게이트 G.atr 와 같은 식 (마지막 값이 G.atr(df) 와 같다 — 시험에서 확인)."""
    c = df["Close"]
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - c.shift()).abs(), (df["Low"] - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    """각 봉을 전일 종가 대비 (갭 g, 고가 h, 저가 l, 종가 c)로 바꾸고 전일까지의 ATR 로 나눈다. 앞쪽 ATR 준비 구간은 버린다."""
    pc, a = df["Close"].shift(1), atr_series(df).shift(1)
    out = pd.DataFrame({"g": (df["Open"] - pc) / a, "h": (df["High"] - pc) / a, "l": (df["Low"] - pc) / a, "c": (df["Close"] - pc) / a})
    return out.iloc[ATR_N:].replace([np.inf, -np.inf], np.nan).dropna()


def earnings_events(index: pd.DatetimeIndex, earn_dates) -> list[tuple[int, int | None]]:
    """실적 발표일마다 (발표일 봉 위치, 다음 거래일 봉 위치). 발표일이 휴장이면 그 뒤 첫 거래일(4일 안)."""
    ev = []
    for d in sorted(pd.Timestamp(x).normalize() for x in earn_dates):
        p = int(index.searchsorted(d))
        if p < len(index) and (index[p] - d).days <= 4:
            ev.append((p, p + 1 if p + 1 < len(index) else None))
    return ev


def block_starts(ok: np.ndarray, block: int = BLOCK) -> np.ndarray:
    """블록 시작 위치: 그 자리부터 block 개가 모두 쓸 수 있는 봉(ok)일 때만."""
    n = len(ok)
    if n < block:
        return np.array([], dtype=int)
    run = np.convolve(ok.astype(int), np.ones(block, dtype=int), mode="valid")
    return np.flatnonzero(run == block)


def draw_index(rng: np.random.Generator, starts: np.ndarray, n_paths: int, horizon: int, block: int = BLOCK) -> np.ndarray:
    """경로별 표본 봉 위치 (n_paths × horizon). 블록 시작점을 고르게 뽑아 이어 붙인다."""
    nb = math.ceil(horizon / block)
    pick = starts[rng.integers(0, len(starts), size=(n_paths, nb))]
    return (pick[:, :, None] + np.arange(block)[None, None, :]).reshape(n_paths, nb * block)[:, :horizon]


def simulate(paths: np.ndarray, p0u: float, slip: float, stop_atr: float, rr: float, holding: int) -> dict:
    """ATR 단위 경로(n × 일수 × [g,h,l,c])를 플랜 규칙으로 따라간다 (게이트 update_book·_check_exit 와 같은 계산).

    p0u = 신호일 종가 ÷ ATR (비용 계산용). 진입 = 첫날 시가(+비용), 손절가 = 시가 − stop_atr, 목표가 = 매수가 + rr × (매수가 − 손절가).
    반환 배열: kind(0 미도달·1 목표·2 손절), R, mae_r, mfe_r, exit_k(청산한 날 위치), done(끝났는지 — 일수가 모자라면 False).
    """
    n, days, _ = paths.shape
    o0 = paths[:, 0, 0]
    fill = o0 + slip * (p0u + o0)
    stop = o0 - stop_atr
    per = fill - stop
    tgt = fill + rr * per
    prev = np.zeros(n)
    alive = np.isfinite(o0) & (per > 0)
    kind = np.zeros(n, dtype=np.int8)
    ex = np.full(n, np.nan)
    exit_k = np.full(n, -1, dtype=int)
    mae, mfe = np.full(n, np.inf), np.full(n, -np.inf)
    for k in range(min(days, holding)):
        g, h, l, c = (paths[:, k, j] for j in range(4))
        o, hi, lo, cl = prev + g, prev + h, prev + l, prev + c
        ok = alive & np.isfinite(cl)
        hit_s = ok & (lo <= stop)
        hit_t = ok & ~hit_s & (hi >= tgt)
        exp = ok & ~hit_s & ~hit_t & (k + 1 >= holding)
        ex_s = np.minimum(stop, o) if k > 0 else stop          # 둘째 날부터: 갭으로 손절가 아래에서 시작하면 시가 체결
        ex_t = np.maximum(tgt, o) if k > 0 else tgt
        first = o if k > 0 else np.full(n, np.nan)              # 청산일에는 청산 뒤 가격을 겪지 않았다 (시가만 확실)
        lo_eff = np.where(hit_s, ex_s, np.where(hit_t, first, lo))
        hi_eff = np.where(hit_t, ex_t, np.where(hit_s, first, hi))
        mae = np.where(ok, np.fmin(mae, lo_eff), mae)
        mfe = np.where(ok, np.fmax(mfe, hi_eff), mfe)
        ex = np.where(hit_s, ex_s, np.where(hit_t, ex_t, np.where(exp, cl, ex)))
        kind = np.where(hit_s, 2, np.where(hit_t, 1, kind)).astype(np.int8)
        out = hit_s | hit_t | exp
        exit_k = np.where(out, k, exit_k)
        alive = alive & ~out
        prev = cl
    done = exit_k >= 0
    net = ex - slip * (p0u + ex)                                # 청산가도 비용만큼 불리하게
    with np.errstate(invalid="ignore", divide="ignore"):
        r = (net - fill) / per
        mae_r = (np.where(np.isfinite(mae), mae, fill) - fill) / per
        mfe_r = (np.where(np.isfinite(mfe), mfe, fill) - fill) / per
    return {"kind": kind, "R": r, "mae_r": mae_r, "mfe_r": mfe_r, "exit_k": exit_k, "done": done,
            "fill": fill, "stop": stop, "target": tgt, "exit": ex}


def demean(x: np.ndarray, ok: np.ndarray) -> tuple[np.ndarray, float]:
    """drift 0 표본: 쓸 수 있는 봉(ok)의 평균 갭·평균 종가 변동을 빼서 '오르내림 평균 0'으로 만든다. 반환: (표본, 뺀 하루 평균 종가 변동[ATR]).
    갭은 평균 갭을, 고가·저가·종가는 평균 종가 변동을 뺀다. 뺀 뒤에도 고가 ≥ 시가·종가, 저가 ≤ 시가·종가가 되게 맞춘다."""
    mg, mc = float(x[ok, 0].mean()), float(x[ok, 3].mean())
    g, c = x[:, 0] - mg, x[:, 3] - mc
    h, l = np.maximum(x[:, 1] - mc, np.maximum(g, c)), np.minimum(x[:, 2] - mc, np.minimum(g, c))
    return np.stack([g, h, l, c], axis=1), mc


def stats(res: dict) -> dict:
    k, n = res["kind"], len(res["kind"])
    return {"p_target_first": round(float((k == 1).sum()) / n, 4), "p_stop_first": round(float((k == 2).sum()) / n, 4),
            "p_neither": round(float((k == 0).sum()) / n, 4), "ev_R": round(float(np.mean(res["R"])), 4),
            "median_MAE_R": round(float(np.median(res["mae_r"])), 4), "median_MFE_R": round(float(np.median(res["mfe_r"])), 4)}


def plan_params(rules: dict, holding: int, entry_day) -> dict:
    return {"slip": G.slip_on(rules, entry_day), "stop_atr": float(rules["risk"]["stop_atr"]), "rr": float(rules["risk"]["reward_risk"]),
            "holding": min(int(holding), MAX_HORIZON)}


def replay(df: pd.DataFrame, signal, pp: dict) -> dict:
    """실제 일봉을 플랜 규칙으로 따라간 결과 1건 (가상 결과·과거 셋업 재실행 공용).

    status: done(청산 끝) / open(아직 진행 중) / no_entry(신호 다음 거래일 봉이 아직 없음) / na(ATR 계산 불가)
    """
    sig = pd.Timestamp(signal)
    hist, after = df[df.index <= sig], df[df.index > sig]
    if len(hist) < ATR_N + 1 or after.empty:
        return {"status": "na" if len(hist) < ATR_N + 1 else "no_entry"}
    a, c0 = G.atr(hist), float(hist["Close"].iloc[-1])
    if not np.isfinite(a) or a <= 0:
        return {"status": "na"}
    bars = after.iloc[:pp["holding"]]
    pc = np.concatenate([[c0], bars["Close"].to_numpy(dtype=float)[:-1]])
    path = np.stack([(bars[col].to_numpy(dtype=float) - pc) / a for col in ("Open", "High", "Low", "Close")], axis=1)[None, :, :]
    res = simulate(path, c0 / a, pp["slip"], pp["stop_atr"], pp["rr"], pp["holding"])
    px = lambda u: round(float(c0 + u * a), 4)   # noqa: E731  (ATR 단위 → 가격)
    out = {"status": "done" if res["done"][0] else "open", "entry_date": bars.index[0].strftime("%Y-%m-%d"),
           "entry": px(res["fill"][0]), "stop": px(res["stop"][0]), "target": px(res["target"][0]), "atr": round(float(a), 4)}
    if res["done"][0]:
        k = int(res["exit_k"][0])
        out |= {"kind": KIND[int(res["kind"][0])], "R": round(float(res["R"][0]), 4), "exit_date": bars.index[k].strftime("%Y-%m-%d"),
                "exit": px(res["exit"][0]), "mae_r": round(float(res["mae_r"][0]), 4), "mfe_r": round(float(res["mfe_r"][0]), 4)}
    return out


def earnings_flag(signal, earnings_date, holding: int) -> tuple[bool | None, int | None]:
    """(보유 구간에 실적이 걸리는지, 진입일 기준 실적일 위치). 게이트 실적 블랙아웃과 같은 식. 실적일을 모르면 (None, None)."""
    if earnings_date is None or pd.isna(earnings_date):
        return None, None
    sig, e = pd.Timestamp(signal), pd.Timestamp(earnings_date).normalize()
    inside = bool(sig < e <= sig + pd.tseries.offsets.BDay(holding + 1))
    return inside, (len(pd.bdate_range(sig, e)) - 2 if inside else None)   # 신호 다음 거래일 = 0


def monte_carlo(df: pd.DataFrame, signal, pp: dict, seed: int, earn_dates=None, earnings_date=None,
                n_paths: int = N_PATHS) -> dict:
    """A. 몬테카를로. df = 그 종목 일봉(신호일 뒤 봉이 섞여 있어도 신호일까지만 쓴다). earn_dates = 과거 실적 발표일 목록 (없으면 None)."""
    sig = pd.Timestamp(signal)
    hist = df[df.index <= sig]
    in_h, j_e = earnings_flag(sig, earnings_date, pp["holding"])
    out = {"earnings_in_horizon": in_h, "earnings_date": None if in_h is None else pd.Timestamp(earnings_date).strftime("%Y-%m-%d"),
           "main": None, "ex": None, "incl": None, "d0": None, "drift_atr_per_day": None, "sample_n": None, "seed": seed, "n_paths": n_paths, "horizon_days": pp["holding"],
           "block_days": BLOCK, "mc_note": ""}
    if hist.empty or hist.index[-1] != sig:
        out["mc_note"] = "N/A: 신호일 일봉 없음"
        return out
    norm = normalize(hist)
    if len(norm) < SAMPLE_BARS:
        out["mc_note"] = f"N/A: 표본 부족 (일봉 {len(norm)}/{SAMPLE_BARS})"
        return out
    a, c0 = G.atr(hist), float(hist["Close"].iloc[-1])
    sample = norm.iloc[-SAMPLE_BARS:]
    x = sample.to_numpy(dtype=float)
    ok = np.ones(len(sample), dtype=bool)
    react = np.empty((0, 4))
    known = earn_dates is not None
    if known:
        pos = {d: i for i, d in enumerate(norm.index)}
        off = len(norm) - SAMPLE_BARS
        rows = []
        for p, q in earnings_events(hist.index, [d for d in earn_dates if pd.Timestamp(d) <= sig]):
            idx = [pos[hist.index[i]] for i in (p, q) if i is not None and hist.index[i] in pos]
            for i in idx:
                if i - off >= 0:
                    ok[i - off] = False
            if idx:
                rows.append(norm.iloc[max(idx, key=lambda i: abs(norm["c"].iloc[i]))].to_numpy(dtype=float))
        react = np.array(rows) if rows else react
    starts = block_starts(ok)
    out |= {"sample_n": int(ok.sum()), "sample_from": sample.index[0].strftime("%Y-%m-%d"), "sample_to": sample.index[-1].strftime("%Y-%m-%d"),
            "earn_bars_removed": int((~ok).sum()) if known else None, "earn_sample_n": int(len(react)) if known else None,
            "atr": round(float(a), 4), "close": round(c0, 4)}
    if len(starts) < MIN_STARTS:
        out["mc_note"] = f"N/A: 쓸 수 있는 블록 시작점 부족 ({len(starts)}/{MIN_STARTS})"
        return out
    rng = np.random.default_rng(seed)
    idx = draw_index(rng, starts, n_paths, pp["holding"])
    paths = x[idx]
    sim = lambda p: stats(simulate(p, c0 / a, pp["slip"], pp["stop_atr"], pp["rr"], pp["holding"]))   # noqa: E731
    out["ex"] = sim(paths)
    x0, out["drift_atr_per_day"] = demean(x, ok)     # drift 0 버전: 같은 블록 뽑기(같은 seed)로 평균만 뺀 표본
    out["drift_atr_per_day"] = round(out["drift_atr_per_day"], 5)
    paths0 = x0[idx]
    out["d0"] = sim(paths0)
    out["main"] = "ex_earnings" if known else "all_bars"
    if not known:
        out["mc_note"] = "실적일 자료 없음 — 실적 봉 분리 없이 계산"
    if in_h:
        if not known or len(react) < MIN_EARN_BARS:
            out["mc_note"] = (out["mc_note"] + " · " if out["mc_note"] else "") + f"실적 포함 버전 N/A (과거 실적 반응 봉 {len(react)}/{MIN_EARN_BARS})"
        elif j_e is not None and 0 <= j_e < pp["holding"]:
            pick = react[rng.integers(0, len(react), size=n_paths)]
            with_e, with_e0 = paths.copy(), paths0.copy()
            with_e[:, j_e, :] = pick
            with_e0[:, j_e, :] = pick                # 실적 반응 봉은 평균을 빼지 않는다 (사건 봉이지 추세가 아님)
            out["incl"], out["main"], out["d0"] = sim(with_e), "incl_earnings", sim(with_e0)
        else:
            out["incl"], out["main"] = dict(out["ex"]), "incl_earnings"
            out["mc_note"] = "실적일이 보유 마지막 날 뒤 — 실적 포함 버전은 제외 버전과 같음"
    return out


def hist_replay(mask: pd.DataFrame, frames: dict, signal, pp: dict, self_ticker: str, years: int = HIST_YEARS) -> dict:
    """B. 과거 동일 셋업 재실행. mask = 날짜×종목 발동 여부(부서 규칙 코드가 만든 것), frames = 종목별 일봉(수정주가).

    신호일 이전 years 년 안의 발동만, 신호일 전에 청산이 끝난 것만 센다. 같은 종목이 보유 중일 때의 재발동은 세지 않는다.
    """
    sig = pd.Timestamp(signal)
    lo = sig - pd.DateOffset(years=years)
    n = win = loss = neither = n_self = 0
    rs = []
    for t in mask.columns:
        df = frames.get(t)
        if df is None:
            continue
        col = mask[t].fillna(False).astype(bool)
        busy_until = None
        for s in col.index[col.to_numpy() & (col.index >= lo) & (col.index < sig)]:
            if busy_until is not None and s <= busy_until:
                continue
            res = replay(df, s, pp)
            if res["status"] != "done":
                continue
            ex = pd.Timestamp(res["exit_date"])
            if ex >= sig:
                continue
            busy_until = ex
            n += 1
            n_self += t == self_ticker
            win += res["kind"] == "target"
            loss += res["kind"] == "stop"
            neither += res["kind"] == "neither"
            rs.append(res["R"])
    return {"hist_n": n, "hist_win": int(win), "hist_loss": int(loss), "hist_neither": int(neither),
            "avg_R_hist": round(float(np.mean(rs)), 4) if rs else None, "hist_n_self": int(n_self), "hist_n_sector": n - int(n_self),
            "low_sample": n < LOW_SAMPLE_N}


HIST_NA = {"hist_n": None, "hist_win": None, "hist_loss": None, "hist_neither": None, "avg_R_hist": None,
           "hist_n_self": None, "hist_n_sector": None, "low_sample": None}
MAIN_KEYS = ["p_target_first", "p_stop_first", "p_neither", "ev_R", "median_MAE_R", "median_MFE_R"]


def predict(sig: dict, df: pd.DataFrame, rules: dict, holding: int, earn_dates=None, hist: dict | None = None,
            hist_note: str = "", n_paths: int = N_PATHS) -> dict:
    """신호 1건의 예측 줄 (JSONL 한 줄). sig: id·signal_date·ticker·group·depts·sector·earnings·fails. hist = hist_replay 결과 또는 None(N/A)."""
    signal = pd.Timestamp(sig["signal_date"])
    pp = plan_params(rules, holding, signal + pd.Timedelta(days=1))
    mc = monte_carlo(df, signal, pp, seed_for(sig["id"]), earn_dates, sig.get("earnings"), n_paths)
    main = mc["incl"] if mc["main"] == "incl_earnings" else mc["ex"]
    a, c0 = mc.get("atr"), mc.get("close")
    plan = {"entry_plan": None, "stop_plan": None, "target_plan": None}
    if a and c0:   # 신호일 종가 기준 참고 계획 (게이트 로그와 같은 식). 실제 진입은 다음 거래일 시가
        per = pp["stop_atr"] * a
        plan = {"entry_plan": round(c0, 2), "stop_plan": round(c0 - per, 2), "target_plan": round(c0 + pp["rr"] * per, 2)}
    h = hist if hist is not None else HIST_NA
    return {"id": sig["id"], "signal_date": signal.strftime("%Y-%m-%d"), "ticker": sig["ticker"], "group": sig["group"],
            "depts": sig.get("depts"), "sector": sig.get("sector"), "fails": sig.get("fails") or "",
            **{k: (main[k] if main else None) for k in MAIN_KEYS},
            **{k: h[k] for k in ("hist_n", "hist_win", "hist_loss", "avg_R_hist")},
            "earnings_in_horizon": mc["earnings_in_horizon"], "low_sample": h["low_sample"], "seed": mc["seed"],
            "data_asof": signal.strftime("%Y-%m-%d"),
            # 목표의 R 배수(비용 전 계획 값)와 drift 0 버전 (표본의 평균 오르내림을 뺀 것 — 대표 값과 같은 버전·같은 seed)
            "target_R": pp["rr"], **{f"{k}_d0": (mc["d0"][k] if mc["d0"] else None) for k in ("p_target_first", "p_stop_first", "ev_R")},
            "drift_atr_per_day": mc["drift_atr_per_day"],
            # ── 여기부터 부가 정보 ──
            "main": mc["main"], "ex": mc["ex"], "incl": mc["incl"], "earnings_date": mc["earnings_date"],
            "hist_neither": h["hist_neither"], "hist_n_self": h["hist_n_self"], "hist_n_sector": h["hist_n_sector"],
            "hist_setup": sig.get("setup"), "hist_note": hist_note, **plan, "atr": a, "slip": pp["slip"],
            "horizon_days": mc["horizon_days"], "n_paths": mc["n_paths"], "block_days": mc["block_days"],
            "sample_n": mc["sample_n"], "sample_from": mc.get("sample_from"), "sample_to": mc.get("sample_to"),
            "earn_bars_removed": mc.get("earn_bars_removed"), "earn_sample_n": mc.get("earn_sample_n"), "mc_note": mc["mc_note"],
            "version": VERSION}
