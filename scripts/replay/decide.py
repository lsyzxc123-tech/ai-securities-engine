"""[2] 애널리스트 판단 재현 — 배치 API로 제출·수거, 실전과 같은 데스크 통합.

- 요청 내용은 실전 analysts.run_agent() 가 만드는 것을 그대로 가로채서 쓴다 (지침·출력 규칙·입력 형식·모델·max_tokens 동일)
- 답변 해석도 run_agent() 를 그대로 쓴다 (특징표에 없는 종목·중복 제거, 점수 0~100, 최대 추천 수)
- 실패(오류·잘림·JSON 오류·모델 불일치) → 그 호출만 1회 재제출. 또 실패하면 그날 전체 무효 (다시 안 돌림)
- 호출 기록은 replay/<ID>/api_usage.csv 에만 (실전 ledger/api_usage.csv·하루 상한과 분리). 비용 상한 $1.00
"""
import json
import os
import shutil
import sys
from pathlib import Path

import pandas as pd
import yaml

import analysts as A
from replay import check
from replay.common import (BATCH_PRICE, COST_CAP_USD, LIMITS, MAX_INVALID_DAYS, OUT, SNAP, STATE, USAGE,
                           now_utc, read_json, sha_file, tg, write_json)

REQ = OUT / "requests.jsonl"
RAW = OUT / "raw_results.jsonl"
AGENT_OUT = OUT / "agents"
DESK_OUT = OUT / "candidates"
PROMPTS = OUT / "prompts"


class _Captured(Exception):
    pass


def capture_request(agent: dict, asof: str, table: str, news_text: str, universe: set, ev: dict, ai: dict) -> dict:
    """run_agent() 가 call() 에 넘기는 값을 그대로 받아 온다 (실제 호출 없음)."""
    box = {}

    def fake(model, system, user, max_tokens, job, daily_cap):
        box.update(model=model, system=system, user=user, max_tokens=max_tokens)
        raise _Captured

    orig = A.call
    A.call = fake
    try:
        A.run_agent(agent, asof, table, news_text, universe, ev, ai)
    except _Captured:
        pass
    finally:
        A.call = orig
    return box


def parse_with_live(agent: dict, asof: str, text: str, universe: set, ev: dict, ai: dict) -> list[dict]:
    """답변 해석은 run_agent() 그대로 (call 만 받아 둔 답으로 바꿈)."""
    orig = A.call
    A.call = lambda *a, **k: text
    try:
        return A.run_agent(agent, asof, "", "", universe, ev, ai)
    finally:
        A.call = orig


def day_inputs(d: str) -> tuple[str, str, set]:
    """analysts.main() 과 같은 방식으로 특징표·뉴스 문자열을 만든다."""
    df = pd.read_csv(SNAP / f"{d}.csv")
    table = df.to_csv(index=False, float_format="%.2f")
    npath = SNAP / f"{d}-news.json"
    news_d = json.loads(npath.read_text(encoding="utf-8")) if npath.exists() else {}
    news_text = "\n".join(f"{t}: " + " | ".join(v) for t, v in news_d.items())
    return table, news_text, set(df["ticker"])


def desk_consensus(res: pd.DataFrame, n_incumbent: int, top_n: int) -> pd.Series:
    """analysts.main() 의 데스크 통합 추천 계산과 같은 식."""
    inc = res[res["status"] == "incumbent"].copy()
    if inc.empty:
        return pd.Series(dtype=float)
    inc["norm"] = inc.groupby("dept")["score"].rank(pct=True)
    desk = (inc.groupby("ticker")["norm"].sum() / max(1, n_incumbent) * 100).round(2)
    return desk.sort_values(ascending=False).head(top_n)


def cost(model: str, tin: int, tout: int) -> float:
    pi, po = BATCH_PRICE[model]
    return tin / 1e6 * pi + tout / 1e6 * po


def spent() -> float:
    if not USAGE.exists():
        return 0.0
    u = pd.read_csv(USAGE)
    return float(sum(cost(m, i, o) for m, i, o in zip(u["model"], u["input_tokens"], u["output_tokens"])))


def log_usage(cid: str, model: str, tin: int, tout: int) -> None:
    new = not USAGE.exists()
    with USAGE.open("a", encoding="utf-8") as f:
        if new:
            f.write("timestamp_utc,custom_id,model,input_tokens,output_tokens\n")
        f.write(f"{now_utc()},{cid},{model},{tin},{tout}\n")


def client():
    import anthropic
    return anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])


def preflight(c, model: str) -> None:
    """판단과 무관한 짧은 시험 호출 1건: 응답의 model 값이 설정과 같은지 제출 전에 확인 (다르면 전부 무효가 되므로)."""
    m = c.messages.create(model=model, max_tokens=16, messages=[{"role": "user", "content": "Reply with: ok"}])
    log_usage("preflight", m.model, m.usage.input_tokens, m.usage.output_tokens)
    if m.model != model:
        check.set_status("prepare_failed", reason=f"응답 모델 {m.model} ≠ 설정 {model}")
        raise RuntimeError(f"응답 모델 {m.model} 이 설정 {model} 과 다름 — 제출 안 함")
    print(f"시험 호출 통과: 응답 모델 {m.model}")


def worst_cost(reqs: list[dict], c) -> float:
    """제출 전 최악 비용: 입력은 토큰 세기(무료)로 1건 재고 글자 수 비례로 늘림, 출력은 max_tokens 전부."""
    r0 = reqs[0]["params"]
    n0 = c.messages.count_tokens(model=r0["model"], system=r0["system"], messages=r0["messages"]).input_tokens
    ch0 = len(r0["system"]) + len(r0["messages"][0]["content"])
    tot = 0.0
    for r in reqs:
        p = r["params"]
        tin = n0 * (len(p["system"]) + len(p["messages"][0]["content"])) / ch0 * 1.10
        tot += cost(p["model"], int(tin), p["max_tokens"])
    return tot


def ready() -> None:
    """잠금 전 준비: 요청 만들기 + 시험 호출 1건(판단 아님) + 최악 비용 확인. 배치는 내지 않는다."""
    limits = yaml.safe_load(LIMITS.read_text(encoding="utf-8"))
    ev, ai = limits["evolution"], limits["ai"]
    reg = json.loads(Path(A.REG).read_text(encoding="utf-8"))
    active = [a for a in reg["agents"] if a["status"] in ("incumbent", "shadow")]
    active = sorted(active, key=lambda x: x["status"] != "incumbent")
    PROMPTS.mkdir(parents=True, exist_ok=True)
    agents = []
    for a in active:   # 지침 사본을 남겨 이후 지침이 바뀌어도 해석에 영향 없게
        dst = PROMPTS / Path(a["file"]).name
        shutil.copyfile(a["file"], dst)
        agents.append({**a, "file": str(dst), "sha256": sha_file(dst)})
    days = sorted(p.stem for p in SNAP.glob("????-??-??.csv"))
    reqs = []
    for d in days:
        table, news_text, uni = day_inputs(d)
        for a in agents:
            b = capture_request(a, d, table, news_text, uni, ev, ai)
            reqs.append({"custom_id": f"{d}__{a['id']}",
                         "params": {"model": b["model"], "max_tokens": b["max_tokens"], "system": b["system"],
                                    "messages": [{"role": "user", "content": b["user"]}]}})
    REQ.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reqs), encoding="utf-8")
    c = client()
    preflight(c, ai["analyst_model"])
    worst = worst_cost(reqs, c)
    if spent() + worst > COST_CAP_USD:
        raise RuntimeError(f"최악 비용 ${worst:.2f} + 사용 ${spent():.2f} > 상한 ${COST_CAP_USD:.2f} — 잠금·제출 안 함")
    write_json(STATE, {"created_at": now_utc(), "days": days, "agents": agents, "ev": ev, "ai": ai,
                       "n_incumbent": sum(a["status"] == "incumbent" for a in reg["agents"]),
                       "model": ai["analyst_model"], "requests_sha256": sha_file(REQ), "n_requests": len(reqs),
                       "worst_cost_usd": round(worst, 4), "ready": True, "batches": [], "attempts": {}})
    print(f"제출 준비 완료: 요청 {len(reqs)}건 (거래일 {len(days)}일 × {len(agents)}명), 최악 비용 ${worst:.2f}")


def is_ready() -> bool:
    st = read_json(STATE, {})
    return bool(st.get("ready")) and REQ.exists() and sha_file(REQ) == st.get("requests_sha256")


def submit(ids: list[str] | None = None, round_no: int = 1) -> None:
    """배치 제출 (잠금 뒤에만). ids 가 있으면 그 요청만 재제출."""
    st = read_json(STATE, {})
    if not is_ready():
        raise RuntimeError("제출 준비(ready)가 안 됐거나 요청 파일이 바뀜 — 제출 안 함")
    allreq = [json.loads(l) for l in REQ.read_text(encoding="utf-8").splitlines()]
    if ids is None:
        if check.status() != "locked":
            raise RuntimeError(f"잠금 상태가 아님 ({check.status()}) — 잠금 전에는 배치를 내지 않음")
        if st["batches"]:
            raise RuntimeError("이미 제출됨 — 다시 제출하지 않음")
        reqs = allreq
    else:
        by = {r["custom_id"]: r for r in allreq}
        reqs = [by[i] for i in ids]
    if not reqs:
        print("제출할 요청 없음")
        return
    c = client()
    worst = st["worst_cost_usd"] if ids is None else worst_cost(reqs, c)
    if spent() + worst > COST_CAP_USD:
        if ids is None:
            raise RuntimeError(f"최악 비용 ${worst:.2f} + 사용 ${spent():.2f} > 상한 ${COST_CAP_USD:.2f} — 제출 안 함")
        print(f"재제출 최악 비용 ${worst:.2f} 이 상한을 넘김 — 재제출 안 함 (해당 날짜 무효)")
        st.setdefault("cap_blocked", []).extend(ids)
        write_json(STATE, st)
        return
    batch = c.messages.batches.create(requests=reqs)
    for r in reqs:
        st["attempts"][r["custom_id"]] = st["attempts"].get(r["custom_id"], 0) + 1
    st["batches"].append({"id": batch.id, "round": round_no, "n": len(reqs), "submitted_at": now_utc(),
                          "worst_cost_usd": round(worst, 4), "collected": False})
    write_json(STATE, st)
    check.set_status("submitted", batch_ids=[b["id"] for b in st["batches"]])
    print(f"배치 제출 {batch.id}: {len(reqs)}건 (최악 비용 ${worst:.2f}, 상한 ${COST_CAP_USD:.2f})")
    if round_no == 1:
        tg(f"🧪 <b>과거 재현 시작</b> ({OUT.name})\n- 판단 {len(reqs)}건 배치 제출 (거래일 {len(st['days'])}일 × "
           f"{len(st['agents'])}명)\n- 최악 비용 ${worst:.2f} / 상한 ${COST_CAP_USD:.2f}\n"
           f"- 다음: 결과 수거 (보통 1시간 안)")


def collect() -> None:
    st = read_json(STATE, None)
    if not st or not st.get("batches"):
        raise RuntimeError("제출된 배치 없음")
    c = client()
    pending = [b for b in st["batches"] if not b["collected"]]
    if not pending:
        print("수거할 배치 없음 (이미 완료)")
        return
    ok_texts = read_json(OUT / "ok_texts.json", {})
    fail = {}
    for b in pending:
        info = c.messages.batches.retrieve(b["id"])
        if info.processing_status != "ended":
            print(f"배치 {b['id']} 아직 처리 중 ({info.request_counts}) — 나중에 다시 수거")
            write_json(STATE, st)
            return
        with RAW.open("a", encoding="utf-8") as raw:
            for r in c.messages.batches.results(b["id"]):
                cid, res = r.custom_id, r.result
                rec = {"custom_id": cid, "round": b["round"], "type": res.type}
                if res.type == "succeeded":
                    m = res.message
                    log_usage(cid, m.model, m.usage.input_tokens, m.usage.output_tokens)
                    text = "".join(x.text for x in m.content if getattr(x, "type", "") == "text")
                    rec.update(model=m.model, stop_reason=m.stop_reason, text=text,
                               input_tokens=m.usage.input_tokens, output_tokens=m.usage.output_tokens)
                    if m.model != st["model"]:
                        fail[cid] = f"모델 불일치 {m.model}"
                    elif m.stop_reason == "max_tokens":
                        fail[cid] = "출력 상한에서 잘림"
                    else:
                        try:
                            if not isinstance(A.parse_json(text), dict):
                                raise ValueError("JSON 객체 아님")
                            ok_texts[cid] = text
                        except Exception as e:
                            fail[cid] = f"JSON 오류 {type(e).__name__}"
                else:
                    fail[cid] = f"배치 결과 {res.type}"
                rec["fail"] = fail.get(cid)
                raw.write(json.dumps(rec, ensure_ascii=False) + "\n")
        b["collected"] = True
        b["collected_at"] = now_utc()
    write_json(OUT / "ok_texts.json", ok_texts)
    st.setdefault("fail_reasons", {}).update(fail)
    retry = [cid for cid in fail if st["attempts"].get(cid, 0) < 2]
    write_json(STATE, st)
    if retry:
        print(f"실패 {len(fail)}건 중 {len(retry)}건 재제출")
        submit(retry, round_no=max(b["round"] for b in st["batches"]) + 1)
        return
    finalize()


def finalize() -> None:
    st = read_json(STATE, None)
    ok_texts = read_json(OUT / "ok_texts.json", {})
    ev, ai, agents = st["ev"], st["ai"], st["agents"]
    AGENT_OUT.mkdir(parents=True, exist_ok=True)
    DESK_OUT.mkdir(parents=True, exist_ok=True)
    invalid = {}
    for d in st["days"]:
        _, _, uni = day_inputs(d)
        rows, bad = [], []
        for a in agents:
            cid = f"{d}__{a['id']}"
            if cid not in ok_texts:
                bad.append(f"{a['id']}: {st.get('fail_reasons', {}).get(cid, '결과 없음')}")
                continue
            try:
                picks = parse_with_live(a, d, ok_texts[cid], uni, ev, ai)
            except Exception as e:
                bad.append(f"{a['id']}: 해석 실패 {type(e).__name__}")
                continue
            rows += [{"date": d, "dept": a["id"], "status": a["status"], **p} for p in picks]
        if bad:   # 실전과 같음: 한 명이라도 실패하면 그날 저장 안 함
            invalid[d] = bad
            continue
        res = pd.DataFrame(rows, columns=["date", "dept", "status", "ticker", "score", "reason"])
        res.to_csv(AGENT_OUT / f"{d}.csv", index=False)
        desk = desk_consensus(res, st["n_incumbent"], ev["desk_top_n"])
        pd.DataFrame({"date": d, "dept": "analyst-desk", "ticker": desk.index, "score": desk.values}) \
            .to_csv(DESK_OUT / f"{d}-analyst-desk.csv", index=False)
    seal = {str(p): sha_file(p) for p in sorted(list(AGENT_OUT.glob("*.csv")) + list(DESK_OUT.glob("*.csv")))}
    st.update(invalid_days=invalid, finalized_at=now_utc(), seal=seal, cost_usd=round(spent(), 4))
    write_json(STATE, st)
    whole_invalid = len(invalid) > MAX_INVALID_DAYS
    check.set_status("decided", invalid_days=len(invalid), replay_invalid=whole_invalid,
                     cost_usd=round(spent(), 4))
    n_calls = sum(1 for _ in USAGE.read_text(encoding="utf-8").splitlines()[1:]) if USAGE.exists() else 0
    msg = (f"🧪 <b>과거 재현 판단 완료</b> ({OUT.name})\n"
           f"- 유효 {len(st['days']) - len(invalid)}일 / 무효 {len(invalid)}일 (허용 {MAX_INVALID_DAYS}일)\n"
           f"- 호출 {n_calls}건, 비용 ${spent():.3f} / 상한 ${COST_CAP_USD:.2f}\n")
    msg += ("- ⚠️ 무효일이 허용치를 넘어 <b>재현 전체 무효</b> (평가 기준 2절)\n" if whole_invalid
            else "- 판단 파일 봉인 완료. 채점은 2026-11-19 이후 (10일 성적 확정 뒤)\n")
    print(msg)
    tg(msg)

