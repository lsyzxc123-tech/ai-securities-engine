"""주간 진화 회의 — 애널리스트 경쟁·도태·변이.

스타일 계열(가치·모멘텀·뉴스)마다 정규 1명 + 섀도 최대 1명. 경쟁은 같은 계열 안에서만 한다.
(계열을 넘어 1위를 복제하면 몇 달 안에 전원이 같은 스타일이 되어 다양성이 무너지기 때문)

1) 성적 : 각 에이전트의 상위 추천 평균 초과수익(SPY 대비, %p)을 최근 N주로 비교
2) 승격 : 섀도가 최소 검증 기간을 채우고 같은 계열 정규보다 기준 이상 좋으면 → 섀도 승격, 기존 정규 도태
          (주 1건까지. 도태된 지침은 지우지 않고 기록으로 보관)
3) 퇴출 : 검증 기간 안에 승격 못 한 섀도는 퇴출
4) 변이 : 섀도가 없는 계열 중 정규 성적이 가장 나쁜 계열부터, 그 정규의 지침을 Claude가 변이시켜 새 섀도로 투입
   신설 계열(정규 없음)은 섀도로 시작해 SPY 대비 초과수익이 기준 이상이고 유의하면 정규로 편입, 기한 내 못 하면 폐지
5) 분열 : (자동) 기존 계열이 놓치는 영역을 메울 새 스타일 계열을 Claude가 설계해 섀도로 투입
          — 지침만 새로 쓰고 코드는 안 바뀜. 4주에 최대 1개, 전체 최대 6계열, 신설 계열 검증은 한 번에 하나,
            기존·폐지 계열과 비슷하면 거부.
          (제안) 새 부서·자산군처럼 코드가 필요한 분열은 Issue로만 올림 (사용자 승인)

쓰는 파일: agents/(지침·등록부), reports/진화일지.md — 규칙(firm/limits.yaml)과 코드는 읽기만 한다.

기록만 모드: 애널리스트 지침 동결 기간(비공개 저장소 ops/level4_paths.txt 의 freeze_path, KST)에는
  승격·퇴출·변이·분열을 진화일지에 '제안'으로만 적고 agents/(지침·등록부)는 쓰지 않는다. AI 호출도 하지 않는다.
  동결 목록을 못 읽으면 안전 쪽(기록만)으로 둔다.
제안만 모드: 동결이 아니어도 비공개 저장소 ops/evolve_apply.txt 에 `apply_until YYYY-MM-DD`(KST) 줄이 없거나 날짜가 지났으면
  같은 기록만 모드로 돈다. 즉 동결이 끝나도 지침·등록부는 사용자가 승인 파일(4단계 경로)을 올린 회의에서만 바뀐다.
"""
import json
import re
import sys
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yaml

from llm import call, parse_json

REG = Path("agents/registry.json")
SCORES = Path("ledger/agent_scores.csv")
LIMITS = Path("firm/limits.yaml")
MUTATOR = Path("prompts/mutator.md")
FISSION = Path("prompts/fission.md")
JOURNAL = Path("reports/진화일지.md")
ISSUE = Path("reports/issue_body.md")
LEVEL4 = Path("ops/level4_paths.txt")
APPLY = Path("ops/evolve_apply.txt")   # 승인 파일: apply_until YYYY-MM-DD (KST) — 그 날짜까지의 회의만 반영
FROZEN_PROBE = "agents/x-v1.md"     # 이 경로가 동결 목록에 걸리면 애널리스트 지침 동결로 본다
NAN = float("nan")
GUARD_N_REG, GUARD_M_REG = 30, 10   # docs/research/진화엔진_기준.md 3절 국면 하나 기준


def stats(df: pd.DataFrame, agent_id: str, since: pd.Timestamp, k: int, h: int) -> dict:
    d = df[(df["dept"] == agent_id) & (df["date"] >= since)].dropna(subset=[f"ex_{h}"])
    d = d.sort_values("score", ascending=False).groupby("date").head(k)
    if d.empty:
        return {"n": 0, "mean": NAN, "hit": NAN, "sd": NAN}
    x = d[f"ex_{h}"]
    return {"n": len(d), "mean": x.mean(), "hit": (x > 0).mean() * 100, "sd": x.std(ddof=1) if len(x) > 1 else NAN}


def significant(a: dict, b: dict, z: float) -> tuple[bool, float]:
    """a가 b보다 우연이 아니라고 볼 만큼 좋은지 (평균 차이 ≥ z × 표준오차)."""
    se = ((a["sd"] ** 2) / a["n"] + (b["sd"] ** 2) / b["n"]) ** 0.5
    return (a["mean"] - b["mean"]) >= z * se, se


def fmt(r: dict) -> str:
    return "표본 0" if r["n"] == 0 else f"{r['mean']:+.2f}%p (승률 {r['hit']:.1f}%, n={r['n']})"


def next_id(reg: dict, family: str) -> str:
    vers = [int(a["id"].rsplit("-v", 1)[1]) for a in reg["agents"]
            if a["family"] == family and a["id"].rsplit("-v", 1)[-1].isdigit()]
    return f"{family}-v{max(vers, default=0) + 1}"


def mutate(parent: dict, reg: dict, st: dict, ai: dict, today: date) -> tuple[str, str]:
    lines = [f"- {a['id']} ({a['status']}, {a['style']}): {fmt(st[a['id']])}"
             for a in reg["agents"] if a["id"] in st]
    retired = [f"- {a['id']} ({a['style']}): {a.get('retired_reason', '')}"
               for a in reg["agents"] if a["status"] == "retired" and a["family"] == parent["family"]]
    user = "\n".join([f"[부모: {parent['id']} ({parent['style']})]",
                      Path(parent["file"]).read_text(encoding="utf-8"),
                      "", "[최근 성적]", *lines, "", "[같은 계열에서 퇴출된 에이전트]", *(retired or ["- 없음"])])
    out = parse_json(call(ai["model"], MUTATOR.read_text(encoding="utf-8"), user,
                          ai["max_tokens"] * 2, "evolve", ai["daily_call_cap"]))
    prompt = str(out.get("prompt", "")).strip()
    if not 100 <= len(prompt) <= 4000:
        raise ValueError(f"변이 지침 길이 이상 ({len(prompt)}자)")
    new_id = next_id(reg, parent["family"])
    path = Path(f"agents/{new_id}.md")
    path.write_text(prompt + "\n", encoding="utf-8")
    reg["agents"].append({"id": new_id, "family": parent["family"], "file": path.as_posix(),
                          "style": str(out.get("style", ""))[:40],
                          "status": "shadow", "parent": parent["id"], "created": str(today),
                          "change_summary": str(out.get("change_summary", ""))[:200]})
    return f"변이 투입: {new_id} (부모 {parent['id']}) — {out.get('change_summary', '')}", str(out.get("fission_idea", ""))


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def try_fission(reg: dict, st: dict, ev: dict, ai: dict, today: date) -> str:
    """새 스타일 계열 자동 분열. 조건이 안 맞으면 이유를 돌려준다."""
    agents = reg["agents"]
    alive_fams = {a["family"] for a in agents if a["status"] != "retired"}
    pending = [f for f in alive_fams
               if not any(a["family"] == f and a["status"] == "incumbent" for a in agents)]
    log = reg.setdefault("fission_log", [])
    last = log[-1]["date"] if log else None
    if len(alive_fams) >= ev["fission_max_families"]:
        return f"분열 보류: 계열 수 상한 ({len(alive_fams)}/{ev['fission_max_families']})"
    if pending:
        return f"분열 보류: 신설 계열 검증 중 ({', '.join(sorted(pending))})"
    if last and (today - date.fromisoformat(last)).days < ev["fission_cooldown_weeks"] * 7:
        return f"분열 보류: 마지막 분열({last}) 후 {ev['fission_cooldown_weeks']}주 미경과"
    if not any(a["status"] == "incumbent" and st.get(a["id"], {}).get("n", 0) >= ev["min_picks"] for a in agents):
        return "분열 보류: 판단에 쓸 성적 데이터 부족"

    current = [a for a in agents if a["status"] != "retired"]
    retired_fams = sorted({a["family"] for a in agents} - alive_fams)
    lines = ["[현재 계열]"]
    for a in current:
        r = st.get(a["id"], {"n": 0})
        lines += [f"## {a['family']} — {a['id']} ({a['status']}, {a['style']}): {fmt(r) if r.get('n') else '표본 0'}",
                  Path(a["file"]).read_text(encoding="utf-8")[:800]]
    lines += ["", "[폐지된 계열]"]
    for f in retired_fams:
        last_a = [a for a in agents if a["family"] == f][-1]
        lines.append(f"- {f} ({last_a['style']}): {last_a.get('retired_reason', '')}")
    if not retired_fams:
        lines.append("- 없음")

    out = parse_json(call(ai["model"], FISSION.read_text(encoding="utf-8"), "\n".join(lines),
                          ai["max_tokens"] * 2, "fission", ai["daily_call_cap"]))
    fam = str(out.get("family", "")).strip().lower()
    prompt = str(out.get("prompt", "")).strip()
    log.append({"date": str(today), "family": fam or None, "rationale": str(out.get("rationale", ""))[:300]})
    if not fam:
        return "분열 없음: Claude가 뚜렷한 빈 영역이 없다고 판단"
    if not re.fullmatch(r"[a-z][a-z0-9]{2,20}", fam) or any(a["family"] == fam for a in agents):
        log[-1]["rejected"] = "이름 형식 오류 또는 기존·폐지 계열과 같은 이름"
        return f"분열 거부: 계열 이름 '{fam}' 사용 불가 (형식 오류 또는 기존·폐지 계열과 같은 이름)"
    if not 100 <= len(prompt) <= 4000:
        log[-1]["rejected"] = f"지침 길이 이상 ({len(prompt)}자)"
        return f"분열 거부: 지침 길이 이상 ({len(prompt)}자)"
    sims = [(a["id"], similarity(prompt, Path(a["file"]).read_text(encoding="utf-8")))
            for a in agents if Path(a["file"]).exists()]
    top = max(sims, key=lambda x: x[1]) if sims else ("", 0.0)
    if top[1] >= ev["fission_max_similarity"]:
        log[-1]["rejected"] = f"{top[0]}와 유사도 {top[1]:.2f}"
        return f"분열 거부: {top[0]} 지침과 너무 비슷함 (유사도 {top[1]:.2f})"

    new_id = f"{fam}-v1"
    path = Path(f"agents/{new_id}.md")
    path.write_text(prompt + "\n", encoding="utf-8")
    agents.append({"id": new_id, "family": fam, "file": path.as_posix(), "style": str(out.get("style", ""))[:40],
                   "status": "shadow", "parent": None, "created": str(today), "origin": "fission",
                   "rationale": str(out.get("rationale", ""))[:300]})
    return f"분열: 신설 {fam} 계열 {new_id} 섀도 투입 — {out.get('rationale', '')}"


def league_guard() -> dict:
    """연구 엔진 판정 (docs/research/진화엔진_기준.md, 2026-11-24 고정)을 교체 안전장치로 쓴다.

    반환 {에이전트: 리그 줄}. 계산이 실패하면 빈 dict → 아래 guard_ok 가 모두 False 라 교체·편입은 보류된다 (안전 쪽).
    """
    try:
        import importlib.util   # 이름이 겹치는 scripts/research/engine.py 와 섞이지 않게 파일 경로로 불러옴
        spec = importlib.util.spec_from_file_location(
            "evolution_engine", Path(__file__).resolve().parent / "research" / "evolution" / "engine.py")
        EV = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(EV)
        picks, watch = EV.build_records(EV.load())
        return {r["dept"]: r for r in EV.league(picks, watch)}
    except Exception as e:  # noqa: BLE001
        print(f"::warning::진화 엔진 판정 실패 — 교체·편입 보류: {type(e).__name__}: {e}")
        return {}


def guard_ok(g: dict, aid: str) -> tuple[bool, str]:
    """교체·편입 허용 조건 (기준 5절의 뜻): 두 국면(SPY 200일선 위·아래) 모두 표본 30건·10일 이상, 도태 후보 아님."""
    r = g.get(aid)
    if not r:
        return False, f"{aid}: 진화 엔진 판정 없음"
    short = [k for k, v in r["regimes"].items() if not (v["n"] >= GUARD_N_REG and v["m"] >= GUARD_M_REG)]
    if short:
        return False, f"{aid}: 국면 표본 부족 ({', '.join(short)} 국면 {GUARD_N_REG}건·{GUARD_M_REG}일 미만)"
    if r["verdict"] == "도태 후보":
        return False, f"{aid}: 도태 후보 ({r['why']})"
    return True, ""


def apply_approved(today_kst: date, path: Path = APPLY) -> bool:
    """승인 파일에 오늘(KST) 이상인 apply_until 날짜가 있으면 True. 없거나 못 읽거나 깨지면 False(제안만)."""
    try:
        ends = [date.fromisoformat(m.group(1))
                for m in re.finditer(r"^\s*apply_until\s+(\d{4}-\d{2}-\d{2})\s*(?:#.*)?$",
                                     path.read_text(encoding="utf-8"), re.M)]
    except Exception:  # noqa: BLE001
        return False
    return any(today_kst <= e for e in ends)


def record_only(today_kst: date, path: Path = LEVEL4, apply_path: Path = APPLY) -> tuple[bool, str]:
    """애널리스트 지침 동결 기간이거나 반영 승인이 없으면 (True, 이유). 동결 목록을 못 읽으면 안전 쪽(기록만)."""
    try:
        import pr_level
        rules = pr_level.parse_rules(path.read_text(encoding="utf-8"))
        ends = [until for until, pat in rules.get("freeze_path", []) if re.search(pat, FROZEN_PROBE)]
    except Exception as e:  # noqa: BLE001
        return True, f"동결 목록을 못 읽음 ({type(e).__name__})"
    live = [u for u in ends if today_kst <= u]
    if live:
        return True, f"애널리스트 지침 동결 {max(live)} (KST)까지"
    if not apply_approved(today_kst, apply_path):
        return True, "제안만: 반영 승인 파일(ops/evolve_apply.txt)이 없거나 날짜가 지남"
    return False, ""


def main() -> None:
    today = date.today()
    shadow, shadow_why = record_only(datetime.now(ZoneInfo("Asia/Seoul")).date())
    limits = yaml.safe_load(LIMITS.read_text(encoding="utf-8"))
    ev, ai = limits["evolution"], limits["ai"]
    k, h = ev["picks_per_agent"], ev["horizon"]
    reg = json.loads(REG.read_text(encoding="utf-8"))
    df = pd.read_csv(SCORES) if SCORES.exists() else pd.DataFrame()
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])

    log, decisions, fission = [f"## {today} 주간 진화 회의", ""], [], ""
    done = df.dropna(subset=[f"ex_{h}"]) if not df.empty and f"ex_{h}" in df else pd.DataFrame()

    if done.empty:
        decisions.append(f"보류: {h}일 성적이 확정된 에이전트 추천 없음")
    else:
        window = done["date"].max() - timedelta(weeks=ev["eval_weeks"])
        alive = [a for a in reg["agents"] if a["status"] != "retired"]
        st = {a["id"]: stats(df, a["id"], max(window, pd.Timestamp(a["created"])), k, h) for a in alive}
        log.append(f"성적 (최근 {ev['eval_weeks']}주, 상위 {k}개, {h}일 보유, SPY 대비)")
        log += [f"- {a['id']} ({a['status']}, {a['style']}): {fmt(st[a['id']])}" for a in alive]
        log.append("")
        g = league_guard()
        if g:
            log.append("진화 엔진 판정 (10일 SPY 대비·비용 반영 excess_R, 기준 docs/research/진화엔진_기준.md)")
            log += [f"- {r['dept']}: {r['verdict']} — n={r['n']}, 평균 {r['mean_R']:+.2f}R ({r['why']})"
                    if r["mean_R"] == r["mean_R"] else f"- {r['dept']}: {r['verdict']} — n={r['n']} ({r['why']})"
                    for r in g.values()]
            log.append("")
            for r in g.values():
                if r["verdict"] == "도태 후보":   # 표시만. 등록부 반영은 사용자 승인 (4단계)
                    decisions.append(f"도태 후보 표시: {r['dept']} ({r['why']}) — 자동 반영 안 함, 사용자 승인 필요")

        fams = sorted({a["family"] for a in alive})
        inc = {f: next((a for a in alive if a["family"] == f and a["status"] == "incumbent"), None) for f in fams}
        sh = {f: next((a for a in alive if a["family"] == f and a["status"] == "shadow"), None) for f in fams}

        # 승격·퇴출 (승격은 주 1건, 격차가 큰 계열부터)
        def gap(f):
            s_, i_ = sh[f], inc[f]
            if not s_ or not i_ or st[s_["id"]]["n"] == 0 or st[i_["id"]]["n"] == 0:
                return -1e9
            return st[s_["id"]]["mean"] - st[i_["id"]]["mean"]
        promoted = False
        for f in sorted(fams, key=gap, reverse=True):
            s_, i_ = sh[f], inc[f]
            if not s_:
                continue
            age = (today - date.fromisoformat(s_["created"])).days / 7
            ss = st[s_["id"]]
            if i_ is None:  # 신설 계열: 비교할 정규가 없으므로 SPY 대비 초과수익 자체로 판정
                se1 = ss["sd"] / ss["n"] ** 0.5 if ss["n"] > 1 else NAN
                ok = (age >= ev["shadow_min_weeks"] and ss["n"] >= ev["min_picks"]
                      and ss["mean"] >= ev["promote_margin_pct"] and ss["mean"] >= ev["promote_z"] * se1)
                gok, gwhy = guard_ok(g, s_["id"])
                if ok and not gok:
                    log.append(f"- {s_['id']}: 편입 조건은 맞지만 보류 — {gwhy}")
                if not promoted and ok and gok:
                    s_.update(status="incumbent", promoted=str(today))
                    decisions.append(f"편입: 신설 {f} 계열 {s_['id']} → 정규 ({fmt(ss)})")
                    inc[f], sh[f] = s_, None
                    promoted = True
                elif age >= ev["shadow_max_weeks"]:
                    s_.update(status="retired", retired=str(today),
                              retired_reason=f"신설 계열 {ev['shadow_max_weeks']}주 내 편입 실패 ({fmt(ss)})")
                    decisions.append(f"폐지: 신설 {f} 계열 {s_['id']} (편입 실패)")
                    sh[f] = None
                continue
            ready = (i_ and age >= ev["shadow_min_weeks"] and ss["n"] >= ev["min_picks"]
                     and st[i_["id"]]["n"] >= ev["min_picks"])
            sig, se = significant(ss, st[i_["id"]], ev["promote_z"]) if ready else (False, NAN)
            if ready and gap(f) >= ev["promote_margin_pct"] and not sig:
                log.append(f"- {s_['id']}: 격차 {gap(f):+.2f}%p지만 우연 범위 (기준 {ev['promote_z']}×{se:.2f}) — 승격 보류")
            gok = ready and all(guard_ok(g, x["id"])[0] for x in (s_, i_))
            if ready and gap(f) >= ev["promote_margin_pct"] and sig and not gok:
                why = "; ".join(w for _, w in (guard_ok(g, x["id"]) for x in (s_, i_)) if w)
                log.append(f"- {s_['id']}: 교체 조건은 맞지만 보류 — {why} (국면 구분 없는 교체 금지)")
            if not promoted and ready and gap(f) >= ev["promote_margin_pct"] and sig and gok:
                g = gap(f)
                s_.update(status="incumbent", promoted=str(today))
                i_.update(status="retired", retired=str(today), retired_reason=f"{s_['id']}에게 교체 (격차 {g:+.2f}%p)")
                decisions.append(f"승격: {s_['id']} → {f} 계열 정규 / 도태: {i_['id']} (격차 {g:+.2f}%p)")
                inc[f], sh[f] = s_, None
                promoted = True
            elif age >= ev["shadow_max_weeks"]:
                s_.update(status="retired", retired=str(today),
                          retired_reason=f"{ev['shadow_max_weeks']}주 내 승격 실패 ({fmt(ss)})")
                decisions.append(f"퇴출: 섀도 {s_['id']} ({ev['shadow_max_weeks']}주 내 승격 실패)")
                sh[f] = None

        # 변이: 섀도 없는 계열 중 정규 성적이 나쁜 계열부터
        need = [inc[f] for f in fams if sh[f] is None and inc[f] and st[inc[f]["id"]]["n"] >= ev["min_picks"]]
        need.sort(key=lambda a: st[a["id"]]["mean"])
        if not need:
            decisions.append(f"변이 보류: 섀도 자리가 없거나, 표본 {ev['min_picks']}건 이상인 정규가 없음")
        for parent in need[: ev["mutations_per_week"]]:
            if shadow:   # 기록만: 지침을 새로 쓰지 않고 AI 도 부르지 않는다
                decisions.append(f"변이 후보: {parent['family']} 계열 (부모 {parent['id']}) — 투입 안 함")
                continue
            try:
                msg, idea = mutate(parent, reg, st, ai, today)
                decisions.append(msg)
                fission = fission or idea
            except Exception as e:
                decisions.append(f"변이 실패 ({parent['family']}): {type(e).__name__}: {e}")

        # 자동 분열 (새 스타일 계열)
        if shadow:
            decisions.append("분열: 기록만 모드라 이번 주는 검토하지 않음")
        else:
            try:
                decisions.append(try_fission(reg, st, ev, ai, today))
            except Exception as e:
                decisions.append(f"분열 실패: {type(e).__name__}: {e}")

    if shadow:   # 등록부·지침은 그대로 둔다. 아래 결정은 제안으로만 남는다
        log.insert(2, f"**기록만 모드 ({shadow_why}) — 아래 결정은 제안이다. 등록부·지침에 반영하지 않았다.**")
        log.insert(3, "")
    else:
        REG.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    entry = [*log, *[f"- **{d}**" for d in decisions]]
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    if fission:
        entry.append(f"- 분열 제안 (Issue 등록, 자동 반영 안 함): {fission}")
        ISSUE.write_text(f"주간 진화 회의({today})에서 나온 신규 부서·영역 제안입니다.\n\n{fission}\n\n"
                         "새 코드가 필요하므로 자동 반영하지 않습니다. 진행하려면 Claude Code로 PR을 만들고, "
                         "새 부서는 섀도로 시작해 같은 경쟁 규칙으로 검증합니다. 리스크·컴플라이언스 게이트 내부에는 넣지 않습니다.",
                         encoding="utf-8")
    marker = "\n\n최신 기록이 위에 옵니다.\n"
    old = JOURNAL.read_text(encoding="utf-8") if JOURNAL.exists() else "# 진화일지" + marker
    head, _, rest = old.partition(marker)
    JOURNAL.write_text(f"{head}{marker}\n" + "\n".join(entry) + "\n" + rest, encoding="utf-8")
    print(" / ".join(decisions))


if __name__ == "__main__":
    main()
