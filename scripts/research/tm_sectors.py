"""Time Machine 신호의 섹터 기록 (관측용 — 예측·채점 계산에는 쓰지 않는다)

왜: 관망 신호(부서 후보였지만 티켓이 되지 못한 종목)는 게이트 로그·본사 특징표에 없어 섹터가 비어 있었다.
    2026-11-04 신호 43건 중 32건이 섹터 N/A 여서 "한 섹터에 몰렸는지"를 볼 수 없었다 (docs/실전전환_진입조건_초안2_2026-11-15.md 3절).

하는 일: 종목 → 섹터 기록을 data/research/timemachine/sectors.json 에 쌓는다 (한 번 적은 값은 바꾸지 않는다).
        출처 순서: ① 게이트 로그에 적힌 섹터 ② 본사 특징표 ③ 야후 (gate.meta — 게이트가 티켓에 쓰는 것과 같은 함수, 읽기만)
        못 받으면 적지 않는다 (N/A, 다음 실행에서 다시 시도). 추정으로 채우지 않는다.

지키는 것: 예측 줄(predictions.jsonl)의 sector 칸과 '같은 섹터 종목 찾기'(peers_of)에는 이 기록을 넣지 않는다.
          넣으면 관망 신호의 과거 셋업 재실행 대상이 달라져 예측 내용이 바뀐다 (평가 기준이 고정된 뒤라 바꾸지 않는다).
"""
import json
from collections import Counter
from pathlib import Path

MAX_LOOKUPS = 100   # 한 번 실행에서 야후에 물어보는 종목 수 상한 (실행 시간 보호. 남은 종목은 다음 실행에서)


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save(path: Path, cache: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(sorted(cache.items())), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _yahoo(ticker: str):
    import gate as G   # 읽기 전용
    return G.meta(ticker).get("sector")


def fill(cache: dict, tickers: list[str], known: dict, run_utc: str, lookup=None, max_lookups: int = MAX_LOOKUPS) -> dict:
    """기록에 없는 종목의 섹터를 채운다. 반환: {"added": 새로 적은 수, "asked": 야후에 물어본 수, "failed": 못 받은 종목, "skipped": 상한 때문에 미룬 수}."""
    lookup = lookup or _yahoo
    out = {"added": 0, "asked": 0, "failed": [], "skipped": 0}
    for t in sorted(set(tickers)):
        if t in cache:
            continue   # 한 번 적은 값은 바꾸지 않는다
        src, sec = None, None
        for name, m in known.items():
            if isinstance(m.get(t), str) and m[t]:
                src, sec = name, m[t]
                break
        if sec is None:
            if out["asked"] >= max_lookups:
                out["skipped"] += 1
                continue
            out["asked"] += 1
            try:
                got = lookup(t)
            except Exception:
                got = None
            if isinstance(got, str) and got:
                src, sec = "yahoo", got
            else:
                out["failed"].append(t)
                continue
        cache[t] = {"sector": sec, "src": src, "asof": run_utc}
        out["added"] += 1
    return out


def sector_of(pred: dict, cache: dict):
    """그 신호의 섹터: 예측 줄에 적힌 값이 먼저, 없으면 섹터 기록. 둘 다 없으면 None (N/A)."""
    s = pred.get("sector")
    if isinstance(s, str) and s:
        return s
    c = cache.get(pred["ticker"])
    return c["sector"] if c else None


def composition(preds: list[dict], cache: dict) -> list[dict]:
    """신호일별 섹터 구성 (집중도 관찰용). 한 줄 = 신호일 하나."""
    by_day: dict = {}
    for p in preds:
        by_day.setdefault(p["signal_date"], []).append(sector_of(p, cache))
    rows = []
    for d in sorted(by_day):
        secs = by_day[d]
        known = Counter(s for s in secs if s)
        top = known.most_common(1)[0] if known else (None, 0)
        rows.append({"signal_date": d, "n": len(secs), "n_na": sum(1 for s in secs if not s), "n_sectors": len(known),
                     "top_sector": top[0], "top_n": top[1], "top_share_pct": round(top[1] / len(secs) * 100, 1) if secs and top[0] else None,
                     "counts": dict(known.most_common())})
    return rows


def markdown(rows: list[dict], stat: dict | None = None) -> list[str]:
    L = ["", "## 신호일별 섹터 구성 (기록용 — 예측·채점·판정에 쓰지 않는다)", "",
         "한 섹터에 신호가 몰렸는지 보기 위한 표다. 섹터를 확인하지 못한 종목은 N/A 로 두고 비중 계산의 분모에는 넣는다 (추정으로 채우지 않는다).", "",
         "| 신호일 | 신호 | 섹터 N/A | 섹터 수 | 가장 많은 섹터 | 건수 | 비중 | 구성 |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        comp = ", ".join(f"{k} {v}" for k, v in r["counts"].items()) or "–"
        share = "N/A" if r["top_share_pct"] is None else f"{r['top_share_pct']}%"
        L.append(f"| {r['signal_date']} | {r['n']} | {r['n_na']} | {r['n_sectors']} | {r['top_sector'] or 'N/A'} | {r['top_n']} | {share} | {comp} |")
    if stat is not None:
        L += ["", f"- 이번 실행: 섹터 새로 기록 {stat['added']}종목 · 야후 조회 {stat['asked']}종목 · 못 받음 {len(stat['failed'])}종목"
              + (f" ({', '.join(stat['failed'][:10])}{' 외' if len(stat['failed']) > 10 else ''})" if stat["failed"] else "")
              + (f" · 다음 실행으로 미룸 {stat['skipped']}종목 (한 번에 {MAX_LOOKUPS}종목까지)" if stat["skipped"] else "")]
    return L
