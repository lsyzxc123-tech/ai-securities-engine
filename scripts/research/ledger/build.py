"""의사결정 원장 (decisions) — 모든 후보(채택·거절·관망)를 한 줄씩 한 표로 (읽기 전용, AI 호출 없음, 비용 $0).

사전 등록: research/prereg/R-015-1.md 1절. 기존 연구 자료를 옮겨 담는다(마이그레이션):
  Time Machine 예측·채점(관망 채점 포함) · 거절 종목 추적(REJ) · 그림자 장부 V0~V3 · 게이트 로그 · 특징표 · 애널리스트·부서 점수 · 공식 채점.
기존 파일은 그대로 두고 읽기만 한다. 원장은 매번 원본에서 다시 만든다 (파생 표 — 원본이 정답).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
FEATS = ["ret_5", "ret_20", "ret_60", "rs_20", "rsi14", "dist_ma50", "dist_ma200", "off_52w_high", "rvol", "atr_pct",
         "pe", "fwd_pe", "pb", "rev_yoy", "eps_yoy", "gross_margin", "op_margin", "fcf_margin", "net_debt_ebitda", "share_chg_yoy"]
GROUP = {"승인": "채택", "거절": "거절", "관망": "관망"}


def _jsonl(p: Path) -> pd.DataFrame:
    if not p.exists() or p.stat().st_size == 0:
        return pd.DataFrame()
    return pd.DataFrame([json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()])


def _csv(p: Path) -> pd.DataFrame:
    return pd.read_csv(p) if p.exists() and p.stat().st_size > 0 else pd.DataFrame()


def _dated(folder: Path, pattern: str) -> pd.DataFrame:
    fs = sorted(p for p in folder.glob(pattern) if p.stat().st_size > 0)
    out = []
    for p in fs:
        d = pd.read_csv(p)
        if "date" not in d.columns:
            d["date"] = p.stem[:10]
        out.append(d)
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def load(root: Path = ROOT) -> dict:
    tm = root / "data/research/timemachine"
    feats = {}
    for p in sorted((root / "desk/features").glob("????-??-??.csv")):
        if p.stat().st_size:
            f = pd.read_csv(p)
            feats[p.stem] = f.set_index("ticker")
    cands = [pd.read_csv(p) for p in sorted((root / "desk/candidates").glob("*.csv"))
             if p.stat().st_size and not p.stem.endswith("analyst-desk")]
    return {"pred": _jsonl(tm / "predictions.jsonl"), "scored": _jsonl(tm / "scored.jsonl"),
            "gate": _csv(root / "ledger/gate_log.csv"), "trades": _csv(root / "data/research/trades.csv"),
            "books": _csv(root / "data/research/decisions.csv"), "scores": _csv(root / "ledger/scores.csv"),
            "debate": _csv(root / "ledger/debate.csv"),   # 투자위원회 토론 (진화 4단계, 있으면)
            "agents": _dated(root / "desk/agents", "*.csv"),
            "cands": pd.concat(cands, ignore_index=True) if cands else pd.DataFrame(), "feats": feats}


def _bdays(a: str, b: str) -> float:
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return math.nan
    return float(np.busday_count(a, b))


def build(data: dict, asof: str) -> pd.DataFrame:
    pred, gate = data["pred"], data["gate"]
    base = []
    for r in pred.to_dict("records"):
        base.append({"id": r["id"], "signal_date": str(r["signal_date"]), "ticker": r["ticker"],
                     "decision": GROUP.get(r["group"], r["group"]), "depts": r.get("depts") or "",
                     "sector": r.get("sector"), "fails": r.get("fails") or "",
                     "earnings_in_horizon": r.get("earnings_in_horizon"),
                     "tm_p_target": r.get("p_target_first"), "tm_p_stop": r.get("p_stop_first"), "tm_ev_R": r.get("ev_R"),
                     "entry_plan": r.get("entry_plan"), "stop_plan": r.get("stop_plan"), "target_plan": r.get("target_plan"),
                     "src": "timemachine"})
    seen = {b["id"] for b in base}
    for r in gate.to_dict("records"):            # Time Machine 에 없는 게이트 후보도 넣는다
        i = f"{r['signal_date']}-{r['ticker']}"
        if i in seen:
            continue
        seen.add(i)
        base.append({"id": i, "signal_date": str(r["signal_date"]), "ticker": r["ticker"],
                     "decision": "채택" if r["decision"] == "통과" else "거절", "depts": r.get("depts") or "",
                     "sector": r.get("sector"), "fails": r.get("fails") if isinstance(r.get("fails"), str) else "",
                     "entry_plan": r.get("entry_plan"), "stop_plan": r.get("stop_plan"), "target_plan": r.get("target_plan"),
                     "src": "gate_log"})
    df = pd.DataFrame(base)
    if df.empty:
        return df
    df["n_depts"] = df["depts"].map(lambda s: len([x for x in str(s).split(",") if x.strip()]))

    # 게이트 기록 (같은 신호일·종목의 마지막 판정)
    if not gate.empty:
        g = gate.assign(id=gate["signal_date"].astype(str) + "-" + gate["ticker"]).drop_duplicates("id", keep="last")
        g = g.set_index("id")
        for c in ("composite", "warns", "risk_scale", "rr"):
            df[c] = df["id"].map(g[c]) if c in g else np.nan
        df["gate_decision"] = df["id"].map(g["decision"])
    df["rule_pass"] = df["decision"].eq("채택")

    # 진입 시점 특징값 (그날 특징표)
    feats = data["feats"]
    for c in FEATS:
        df[f"f_{c}"] = [feats[d].at[t, c] if d in feats and t in feats[d].index and c in feats[d].columns else np.nan
                        for d, t in zip(df["signal_date"], df["ticker"])]
    df["sector"] = [s if isinstance(s, str) and s else
                    (feats[d].at[t, "sector"] if d in feats and t in feats[d].index and "sector" in feats[d].columns else None)
                    for s, d, t in zip(df["sector"], df["signal_date"], df["ticker"])]

    # 애널리스트 점수·부서 후보 점수
    ag = data["agents"]
    if not ag.empty:
        p = ag.assign(date=ag["date"].astype(str)).pivot_table(index=["date", "ticker"], columns="dept", values="score", aggfunc="max")
        for dept in p.columns:
            df[f"a_{dept}"] = [p.at[(d, t), dept] if (d, t) in p.index else np.nan for d, t in zip(df["signal_date"], df["ticker"])]
        acols = [f"a_{d}" for d in p.columns]
        df["analyst_n"] = df[acols].notna().sum(axis=1)
        df["analyst_max"] = df[acols].max(axis=1).fillna(0.0)
    else:
        df["analyst_n"], df["analyst_max"] = 0, 0.0
    cd = data["cands"]
    if not cd.empty:
        p = cd.assign(date=cd["date"].astype(str)).pivot_table(index=["date", "ticker"], columns="dept", values="score", aggfunc="max")
        for dept in p.columns:
            df[f"c_{dept}"] = [p.at[(d, t), dept] if (d, t) in p.index else np.nan for d, t in zip(df["signal_date"], df["ticker"])]

    # 대안 규칙 장부 V1~V3 결정 (그림자 장부)
    bk = data["books"]
    if not bk.empty:
        b = bk.assign(id=bk["signal_date"].astype(str) + "-" + bk["ticker"])
        for name in ("V1", "V2", "V3"):
            m = b[b["book"] == name].drop_duplicates("id", keep="last").set_index("id")["decision"]
            df[f"book_{name}"] = df["id"].map(m)

    # 결과 ① Time Machine 가상 3중 장벽 (세 그룹 같은 방식 — 기본 결과)
    sc = data["scored"]
    if not sc.empty:
        s = sc.drop_duplicates("id", keep="last").set_index("id")
        df["out_final"] = df["id"].isin(s.index)
        for a, b_ in (("out_kind", "kind"), ("out_R", "R"), ("out_mae_r", "mae_r"), ("out_mfe_r", "mfe_r"),
                      ("out_exit_date", "exit_date"), ("out_src", "src")):
            df[a] = df["id"].map(s[b_]) if b_ in s else np.nan
    else:
        df["out_final"] = False
        for a in ("out_kind", "out_R", "out_mae_r", "out_mfe_r", "out_exit_date", "out_src"):
            df[a] = np.nan
    entry = [str(np.busday_offset(d, 1, roll="forward")) for d in df["signal_date"]]
    df["out_hold_days"] = [_bdays(e, x) + 1 if isinstance(x, str) else np.nan for e, x in zip(entry, df["out_exit_date"])]

    # 결과 ② 실제 그림자 장부 V0(채택)·거절 추적 REJ
    tr = data["trades"]
    if not tr.empty:
        t = tr[tr["book"].isin(["V0", "REJ"])].drop_duplicates(["book", "id"], keep="last")
        t = t.sort_values("book").drop_duplicates("id", keep="first").set_index("id")   # V0 우선
        for a, b_ in (("act_book", "book"), ("act_status", "status"), ("act_r", "r"), ("act_reason", "reason"),
                      ("act_mae_pct", "mae_pct"), ("act_mfe_pct", "mfe_pct"), ("act_mae_r", "mae_r"), ("act_mfe_r", "mfe_r"),
                      ("act_entry_date", "entry_date"), ("act_exit_date", "exit_date")):
            df[a] = df["id"].map(t[b_]) if b_ in t else np.nan
        df["act_hold_days"] = [_bdays(e, x) + 1 if isinstance(e, str) and isinstance(x, str) else np.nan
                               for e, x in zip(df["act_entry_date"], df["act_exit_date"])]

    # 결과 ③ 공식 채점 (신호 다음 날 시가 → 10거래일째 종가)
    so = data["scores"]
    if not so.empty:
        o = so.assign(id=so["date"].astype(str) + "-" + so["ticker"]).dropna(subset=["ex_10"]).drop_duplicates("id", keep="last")
        o = o.set_index("id")
        df["ret_10"], df["ex_10"] = df["id"].map(o["ret_10"]), df["id"].map(o["ex_10"])
    # 투자위원회 토론 (Bull·Bear 확신, 기록만 — 판정에 안 씀)
    db = data.get("debate", pd.DataFrame())
    if not db.empty and "id" in db:
        t = db.drop_duplicates("id", keep="last").set_index("id")
        for a_, b_ in (("debate_bull_conf", "bull_conf"), ("debate_bear_conf", "bear_conf"), ("debate_net_conf", "net_conf"),
                       ("debate_bear_key", "bear_key"), ("debate_status", "status"), ("debate_cost_usd", "cost_usd")):
            df[a_] = df["id"].map(t[b_]) if b_ in t else np.nan
    df["asof"] = asof
    return df.sort_values(["signal_date", "decision", "ticker"]).reset_index(drop=True)


def summary(df: pd.DataFrame) -> pd.DataFrame:
    """결정별 표본 수·확정 수·평균 R·MAE·MFE·보유일 (숫자만, 판정 아님)."""
    if df.empty:
        return pd.DataFrame()
    g = df.groupby("decision")
    fin = df[df["out_final"]].groupby("decision")
    out = pd.DataFrame({"후보": g.size(), "결과 확정": fin.size(), "평균 R": fin["out_R"].mean(),
                        "이익 비율": fin["out_R"].apply(lambda x: (x > 0).mean()),
                        "평균 MAE(R)": fin["out_mae_r"].mean(), "평균 MFE(R)": fin["out_mfe_r"].mean(),
                        "평균 보유일": fin["out_hold_days"].mean(), "신호일": g["signal_date"].nunique()})
    return out.reindex(["채택", "거절", "관망"]).dropna(how="all")
