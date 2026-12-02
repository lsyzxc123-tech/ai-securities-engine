"""연구원 루프 진행기 — AI 가 아니라 이 스크립트가 규칙(사전 등록·구간·판정·기록)을 지킨다.

하위 명령
  prereg <실험ID>     사전 등록 문서 검사 → main 에 먼저 커밋 (그 뒤로는 고칠 수 없음, 해시 기록)
  evaluate <실험ID>   ① 사전 등록이 그대로인지 확인 ② 실험 코드 검사 ③ 연구 구간 실행·판정(기계적)
                      ④ 합격 변형이 있으면 1개만 보류 구간 1회 확인 ⑤ 기록·텔레그램 ⑥ 최종 합격이면 섀도 등록 PR
  shadow-daily        섀도 등록된 개선안의 매일 기록 (research-shadow.yml)
  shadow-review       섀도 주차·성적 확인, 기준을 넘으면 정식 반영 제안 (사용자 승인 필요, 자동 머지 없음)
파일
  docs/research_backlog.md                   과제 목록
  research/prereg/<실험ID>.md                 사전 등록 (```json 기준 블록 포함)
  research/experiments/<실험ID>/experiment.py 실험 코드: run(data, window, variants) -> {변형: {지표: 값}}
                                              (선택) shadow_daily(data, dir), shadow_metrics(dir) -> {지표: 값}
                                              data 는 하네스가 구간만큼 잘라 넘김 (datasets.py). 실험 코드는 데이터를 직접 못 받음
  data <실험ID>       연구 구간 데이터 준비 (AI 실험 단계 전에, 연구 구간 끝까지만 잘라 저장)
  research/log.json, research/log.md         실험 기록 (성공·실패 모두, 총 시도 횟수)
  research/shadow.json                       섀도 시험 중인 개선안
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoloop import backlog  # noqa: E402
from autoloop import common as C  # noqa: E402
from autoloop import datasets  # noqa: E402

R = Path("research")
LOG = R / "log.json"
LOG_MD = R / "log.md"
SHADOW = R / "shadow.json"
OPS = {"<=": lambda a, b: a <= b, ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, ">": lambda a, b: a > b}
MAX_VARIANTS = 6
BANNED = re.compile(r"^\s*(import|from)\s+(subprocess|socket|requests|urllib|http|shutil|yfinance|curl_cffi|pandas_datareader|autoloop)\b"
                    r"|os\.system|__import__|exec\(|eval\(|\bdownload\(|get_sp500\(|pickle\.load", re.M)
DEAD_PROXY = "http://127.0.0.1:9"   # 실험 코드 실행 중 인터넷 차단


def cache(exp: str, which: str) -> Path:
    return R / "experiments" / exp / "cache" / f"{which}.pkl"


def run_sandboxed(mode: str, exp: str, *args: str, timeout: int = 5400) -> None:
    """실험 코드를 인터넷이 막힌 별도 프로세스에서 실행."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env[k] = DEAD_PROXY
    env["NO_PROXY"] = env["no_proxy"] = ""
    for k in [k for k in env if k.startswith(("GH_", "GITHUB_TOKEN", "TELEGRAM", "ANTHROPIC", "DEPT_"))]:
        env.pop(k)   # 실험 코드에는 비밀값을 주지 않음
    r = subprocess.run([sys.executable, str(Path(__file__).with_name("exp_runner.py")), mode, exp, *args],
                       env=env, timeout=timeout, capture_output=True, text=True)
    print(r.stdout[-3000:])
    if r.returncode != 0:
        raise RuntimeError(f"실험 코드 실행 실패: {r.stderr.strip()[-600:]}")


def run_window(exp: str, which: str, window: dict, variants: list[str]) -> dict:
    data = cache(exp, which)
    if not data.exists():
        raise RuntimeError(f"{which} 데이터가 준비되지 않음 ({data})")
    out = Path(tempfile.mkdtemp()) / "res.json"
    run_sandboxed("run", exp, str(data), json.dumps(window), json.dumps(variants), str(out))
    return json.loads(out.read_text(encoding="utf-8"))


def has_shadow(exp: str) -> bool:
    src = (R / "experiments" / exp / "experiment.py").read_text(encoding="utf-8")
    return bool(re.search(r"^def shadow_daily\(", src, re.M) and re.search(r"^def shadow_metrics\(", src, re.M))


def load(p: Path, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def dump(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def month_count(log: dict) -> int:
    m = C.now_utc().strftime("%Y-%m")
    return sum(1 for e in log.get("experiments", []) if str(e.get("date_utc", "")).startswith(m))


def totals(log: dict) -> tuple[int, int]:
    """(실험 수, 시험한 변형 수) — 이전 연구(prior) 포함."""
    rows = log.get("prior", []) + log.get("experiments", [])
    return len(rows), sum(int(e.get("variants_tried", 0)) for e in rows)


def can_run(st: dict) -> tuple[str, str]:
    """(멈출 이유, 과제ID)."""
    cfg = st.get("research", {})
    log = load(LOG, {})
    if month_count(log) >= int(cfg.get("monthly_max", 4)):
        return f"이번 달 실험 {month_count(log)}회 — 월 상한 {cfg.get('monthly_max', 4)}회 도달", ""
    b = st.get("budget", {}).get("api", {})
    cap = float(st.get("monthly_api_cap_usd", 40.0))
    if b and cap - float(b.get("total", 0)) < float(cfg.get("cost_cap_usd", 2.0)):
        return f"이번 달 남은 API 예산 ${cap - float(b.get('total', 0)):.2f} < 실험 1회 상한 ${cfg.get('cost_cap_usd', 2.0)}", ""
    t = backlog.next_task()
    if not t:
        return "연구 과제 목록에 대기 중인 과제가 없음", ""
    n = 1 + sum(1 for e in log.get("prior", []) + log.get("experiments", []) if e.get("task") == t["id"])
    return "", f"{t['id']}-{n}"


def prereg_path(exp: str) -> Path:
    return R / "prereg" / f"{exp}.md"


def read_prereg(exp: str) -> dict:
    txt = prereg_path(exp).read_text(encoding="utf-8")
    m = re.search(r"```json\s*(\{.*?\})\s*```", txt, re.S)
    if not m:
        raise ValueError("사전 등록 문서에 ```json 기준 블록이 없음")
    j = json.loads(m.group(1))
    need = ["experiment", "task", "hypothesis", "research_window", "holdout_window", "variants", "pass_rule", "select"]
    miss = [k for k in need if k not in j]
    if miss:
        raise ValueError("기준 블록에 빠진 항목: " + ", ".join(miss))
    if j["experiment"] != exp:
        raise ValueError(f"실험 ID 불일치 {j['experiment']} != {exp}")
    if not (1 <= len(j["variants"]) <= MAX_VARIANTS):
        raise ValueError(f"변형 수 {len(j['variants'])} — 1~{MAX_VARIANTS}개만")
    rw, hw = j["research_window"], j["holdout_window"]
    if not rw["end"] < hw["start"]:
        raise ValueError("연구 구간이 보류 구간보다 먼저 끝나야 함")
    for r in j["pass_rule"]:
        if r["op"] not in OPS:
            raise ValueError(f"판정 기호 {r['op']} 는 쓸 수 없음")
    if j.get("data") not in datasets.NAMES:
        raise ValueError(f"data 는 다음 중 하나여야 함: {', '.join(datasets.NAMES)}")
    return j


def digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def cmd_prereg(exp: str) -> int:
    st = C.load_state()
    p = prereg_path(exp)
    try:
        j = read_prereg(exp)
    except Exception as e:
        C.log(st, f"사전 등록 {exp} 거부: {e}")
        C.save_state(st)
        C.commit_push([str(C.STATE)], f"chore(research): 사전 등록 {exp} 거부")
        C.send(f"🔬 연구 {exp}: 사전 등록 문서가 규칙에 맞지 않아 실험을 하지 않아요 ({C.html_escape(e)})")
        return 1
    backlog.set_status(j["task"], "진행")
    # ① 사전 등록 비용(cost.py 가 이미 기록)을 실험 1회 합계에 이어서 센다 (전에는 여기서 $0 으로 지워져 ① 비용이 빠졌음)
    prev = st["research"].get("current") or {}
    carried = float(prev.get("cost_usd") or 0) if prev.get("exp") == exp else 0.0
    st["research"]["current"] = {"exp": exp, "task": j["task"], "prereg_sha256": digest(p), "cost_usd": round(carried, 4)}
    C.log(st, f"사전 등록 {exp} 커밋")
    C.save_state(st)
    C.commit_push([str(p), str(backlog.PATH), str(C.STATE)], f"research: {exp} 사전 등록 (실험 전 고정)")
    C.send(f"🔬 연구 {exp} 사전 등록 완료 (실험 전에 커밋)\n· 가설: {C.html_escape(j['hypothesis'][:200])}\n"
           f"· 변형 {len(j['variants'])}개 · 연구 구간 {j['research_window']['start']}~{j['research_window']['end']}"
           f" · 보류 구간 {j['holdout_window']['start']}~")
    return 0


def cmd_data(exp: str) -> int:
    """AI 실험 단계 전에 연구 구간 데이터만 준비. 보류 구간 데이터는 남기지 않는다."""
    j = read_prereg(exp)
    P = datasets.fetch(j["data"])
    meta = datasets.save(datasets.clip(P, j["research_window"]), cache(exp, "research"))
    del P
    cache(exp, "holdout").unlink(missing_ok=True)
    print(f"연구 구간 데이터 준비: {meta} (앞쪽 여유 {datasets.WARMUP}거래일 포함, {j['research_window']['end']} 이후 없음)")
    return 0


def code_problems(exp: str, j: dict) -> list[str]:
    f = R / "experiments" / exp / "experiment.py"
    if not f.exists():
        return ["실험 코드 없음"]
    src = f.read_text(encoding="utf-8")
    probs = []
    if BANNED.search(src):
        probs.append("허용되지 않은 기능 사용 (외부 실행·네트워크 직접 호출·eval 등)")
    # 보류 구간 날짜를 코드에 직접 쓰지 못하게 (보류 구간은 진행기가 한 번만 넘겨준다)
    hy = int(j["holdout_window"]["start"][:4])
    for y in re.findall(r"\b(20\d\d)-\d\d-\d\d\b", src):
        if int(y) >= hy:
            probs.append(f"보류 구간 날짜({y})가 코드에 들어 있음")
            break
    return probs


def judge(metrics: dict, rule: list[dict]) -> tuple[bool, list[str]]:
    why = []
    for r in rule:
        v = metrics.get(r["metric"])
        if v is None or not OPS[r["op"]](float(v), float(r["value"])):
            why.append(f"{r['metric']} {v} (기준 {r['op']} {r['value']})")
    return not why, why


def fmt(m: dict) -> str:
    return ", ".join(f"{k} {round(v, 3) if isinstance(v, float) else v}" for k, v in list(m.items())[:6])


def cmd_evaluate(exp: str) -> int:
    st = C.load_state()
    log = load(LOG, {"prior": [], "experiments": []})
    cur = st["research"].get("current") or {}
    entry = {"id": exp, "task": exp.rsplit("-", 1)[0], "date_utc": C.now_utc().strftime("%Y-%m-%dT%H:%MZ"),
             "variants_tried": 0, "result": "", "detail": "", "cost_usd": cur.get("cost_usd")}
    files = [str(LOG), str(LOG_MD), str(C.STATE), str(backlog.PATH)]
    try:
        j = read_prereg(exp)
        if cur.get("exp") != exp or digest(prereg_path(exp)) != cur.get("prereg_sha256"):
            raise RuntimeError("사전 등록 문서가 커밋 뒤에 바뀌었거나 기록이 없음")
        probs = code_problems(exp, j)
        if probs:
            raise RuntimeError("실험 코드 검사 실패: " + "; ".join(probs))
        files.append(str(R / "experiments" / exp))
        res = run_window(exp, "research", dict(j["research_window"]), list(j["variants"]))
        entry["variants_tried"] = len(res)
        dump(R / "experiments" / exp / "research_result.json", res)
        ok_vars = {v: m for v, m in res.items() if judge(m, j["pass_rule"])[0]}
        if not ok_vars:
            entry["result"] = "불합격(연구 구간)"
            entry["detail"] = "; ".join(f"{v}: {', '.join(judge(m, j['pass_rule'])[1])}" for v, m in res.items())[:600]
        else:
            key, desc = j["select"]["metric"], j["select"].get("order", "desc") == "desc"
            best = sorted(ok_vars.items(), key=lambda kv: float(kv[1].get(key, 0)), reverse=desc)[0][0]
            # 보류 구간: AI 단계가 끝난 지금 처음 받는다. 최종 후보 1개만, 1번만. 끝나면 데이터 삭제
            datasets.save(datasets.clip(datasets.fetch(j["data"]), j["holdout_window"]), cache(exp, "holdout"))
            try:
                hold = run_window(exp, "holdout", dict(j["holdout_window"]), [best])
            finally:
                cache(exp, "holdout").unlink(missing_ok=True)
            dump(R / "experiments" / exp / "holdout_result.json", hold)
            hm = hold.get(best, {})
            hok, hwhy = judge(hm, j["pass_rule"])
            entry["result"] = "합격" if hok else "불합격(보류 구간)"
            entry["best"] = best
            entry["detail"] = (f"연구 {fmt(ok_vars[best])} / 보류 {fmt(hm)}" + ("" if hok else " — " + "; ".join(hwhy)))[:600]
    except Exception as e:
        entry["result"] = "오류"
        entry["detail"] = f"{type(e).__name__}: {e}"[:600]
    log.setdefault("experiments", []).append(entry)
    dump(LOG, log)
    write_log_md(log)
    backlog.set_status(entry["task"], {"합격": "합격(섀도)", "오류": "진행"}.get(entry["result"], "불합격"))
    st["research"].pop("current", None)
    C.log(st, f"연구 {exp}: {entry['result']}")
    n_exp, n_var = totals(log)
    icon = {"합격": "✅", "오류": "⚠️"}.get(entry["result"], "❌")
    msg = [f"🔬 연구 {exp} 결과: {icon} <b>{entry['result']}</b>",
           f"· {C.html_escape(entry['detail'][:500])}",
           f"· 이번 실험 변형 {entry['variants_tried']}개 · 누적 실험 {n_exp}회 / 시험한 변형 {n_var}개 (많이 시험할수록 우연히 좋아 보일 수 있음)",
           f"· 이번 달 실험 {month_count(log)}/{st['research'].get('monthly_max', 4)}회"]
    msg += [f"· 주의: {C.html_escape(x)}" for x in log.get("notes", [])] if entry["result"] == "합격" else []
    C.save_state(st)
    C.commit_push(files, f"research: {exp} 결과 기록 ({entry['result']})")   # 결과를 먼저 main 에 저장
    if entry["result"] == "합격":
        try:
            pr_n = shadow_pr(st, exp, j)
            msg.append(f"🧪 섀도 등록 PR #{pr_n} — <b>승인 {pr_n}</b> 이면 섀도(비중 0)로만 시험 시작" if pr_n else
                       "· 실험 코드에 섀도 함수(shadow_daily·shadow_metrics)가 없어 섀도 등록은 하지 않음")
        except Exception as e:
            msg.append(f"⚠️ 섀도 등록 PR 만들기 실패: {C.html_escape(e)}")
            C.sh("git", "checkout", "-q", "main", check=False)
        C.save_state(st)
        C.commit_push([str(C.STATE)], f"chore(research): {exp} 섀도 등록 요청 기록")
    C.send("\n".join(msg))
    return 0


def write_log_md(log: dict) -> None:
    n_exp, n_var = totals(log)
    lines = ["# 실험 기록 (성공·실패 모두)", "",
             f"**누적 실험 {n_exp}회 · 시험한 변형 {n_var}개** — 같은 구간에서 여러 번 시험할수록 우연히 좋아 보이는 결과가 나올 수 있다.", ""]
    notes = log.get("notes", [])
    if notes:
        lines += ["## 주의 (판정에 영향)", ""] + [f"- {x}" for x in notes] + [""]
    lines += ["## 실험 목록", "",
              "| 실험 | 과제 | 날짜 | 변형 수 | 결과 | 내용 |", "|---|---|---|---|---|---|"]
    for e in log.get("prior", []) + log.get("experiments", []):
        lines.append(f"| {e['id']} | {e.get('task', '')} | {str(e.get('date_utc', e.get('date', '')))[:10]} | "
                     f"{e.get('variants_tried', '')} | {e.get('result', '')} | {str(e.get('detail', '')).replace('|', '/')[:200]} |")
    LOG_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def shadow_pr(st: dict, exp: str, j: dict) -> int | None:
    if not has_shadow(exp):
        return None
    sh = load(SHADOW, [])
    sh.append({"id": exp, "task": j["task"], "title": j.get("title") or j["hypothesis"][:60], "status": "active",
               "data": j["data"],
               "start": None, "weeks": int((j.get("shadow") or {}).get("weeks", 4)),
               "pass_rule": (j.get("shadow") or {}).get("pass_rule", j["pass_rule"]), "last": {}})
    branch = f"research/{exp}-shadow"
    C.sh("git", "checkout", "-q", "-B", branch, "origin/main")
    dump(SHADOW, sh)
    C.sh("git", "config", "user.name", "autoloop-bot")
    C.sh("git", "config", "user.email", "autoloop-bot@users.noreply.github.com")
    C.sh("git", "add", str(SHADOW))
    C.sh("git", "commit", "-q", "-m", f"research: {exp} 섀도 등록 (비중 0)")
    C.sh("git", "push", "-q", "-f", "origin", f"HEAD:refs/heads/{branch}")
    sha = C.sh("git", "rev-parse", "HEAD")
    pr = C.gh("POST", "/pulls", {"title": f"연구 {exp} 섀도 시험 등록", "head": branch, "base": "main",
                                 "body": f"연구원 루프 합격안을 **섀도(비중 0)** 로만 등록한다. 실전 티켓·장부에는 반영되지 않는다.\n\n"
                                         f"- 사전 등록: `{prereg_path(exp)}`\n- 기록: `{LOG_MD}`\n"
                                         f"- 섀도 기간 {sh[-1]['weeks']}주 뒤 기준을 넘으면 정식 반영을 따로 제안 (사용자 승인 필요)\n\n"
                                         "텔레그램 \"승인 N\" 으로만 머지된다."})
    n = pr["number"]
    C.gh("POST", f"/issues/{n}/labels", {"labels": ["autoloop", "research"]})
    C.set_status(sha, True, "섀도 등록만 (코드 변경 없음)")
    st["reports"][str(n)] = {"sha": sha, "reported_utc": C.now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
                             "title": f"연구 {exp} 섀도 등록"}
    C.sh("git", "checkout", "-q", "main")
    C.workflow_enable("approval-listener.yml", True)
    return n


def cmd_shadow_daily() -> int:
    sh = load(SHADOW, [])
    changed = []
    for s in [x for x in sh if x.get("status") == "active"]:
        d = R / "shadow" / s["id"]
        d.mkdir(parents=True, exist_ok=True)
        try:
            # 섀도도 하네스가 최근 데이터만 잘라서 넘김 (최근 약 1년 + 여유분)
            recent = (C.now_utc() - timedelta(days=370)).strftime("%Y-%m-%d")
            p = cache(s["id"], "shadow")
            datasets.save(datasets.clip(datasets.fetch(s.get("data", "sp500_daily")), {"start": recent, "end": "latest"}), p)
            run_sandboxed("shadow", s["id"], str(p), str(d))
            p.unlink(missing_ok=True)
            if not s.get("start"):
                s["start"] = C.now_utc().astimezone(C.ET).strftime("%Y-%m-%d")
            changed.append(str(d))
            print(f"섀도 {s['id']} 기록")
        except Exception as e:
            print(f"::warning::섀도 {s['id']} 기록 실패: {type(e).__name__}: {e}")
            raise
    if changed:
        dump(SHADOW, sh)
        C.commit_push(changed + [str(SHADOW)], "research: 섀도 매일 기록")
    return 0


def cmd_shadow_review() -> int:
    from datetime import date
    sh = load(SHADOW, [])
    msgs = []
    for s in [x for x in sh if x.get("status") == "active" and x.get("start")]:
        weeks = (date.today() - date.fromisoformat(s["start"])).days // 7
        out = Path(tempfile.mkdtemp()) / "m.json"
        run_sandboxed("metrics", s["id"], str(R / "shadow" / s["id"]), str(out))
        m = json.loads(out.read_text(encoding="utf-8"))
        s["last"] = {"week": weeks, "metrics": m, "updated": C.now_utc().strftime("%Y-%m-%d")}
        if weeks < s["weeks"]:
            continue
        ok, why = judge(m, s["pass_rule"])
        if ok:
            s["status"] = "promote_proposed"
            iss = C.gh("POST", "/issues", {"title": f"정식 반영 제안: 연구 {s['id']}",
                                           "labels": ["autoloop-manual", "research"],
                                           "body": f"섀도 {weeks}주 성적이 사전 등록 기준을 넘었다.\n\n- 성적: {fmt(m)}\n"
                                                   f"- 기준: {s['pass_rule']}\n\n정식 반영은 비중(보호 파일) 변경이라 "
                                                   "자동 머지하지 않는다. 검토 후 승인해 주면 별도 PR 로 반영한다."})
            msgs.append(f"📈 연구 {s['id']} 섀도 {weeks}주 기준 통과 → 정식 반영 제안 #{iss['number']} (GitHub 에서 검토·승인 필요)")
        else:
            s["status"] = "shadow_failed"
            backlog.set_status(s["task"], "불합격")
            msgs.append(f"📉 연구 {s['id']} 섀도 {weeks}주 기준 미달 — 섀도 종료: {'; '.join(why)}")
    dump(SHADOW, sh)
    C.commit_push([str(SHADOW), str(backlog.PATH)], "research: 섀도 주간 확인")
    for x in msgs:
        C.send(x)
    return 0


def main() -> int:
    cmd = sys.argv[1]
    if cmd == "prereg":
        return cmd_prereg(sys.argv[2])
    if cmd == "evaluate":
        return cmd_evaluate(sys.argv[2])
    if cmd == "data":
        return cmd_data(sys.argv[2])
    if cmd == "shadow-daily":
        return cmd_shadow_daily()
    if cmd == "shadow-review":
        return cmd_shadow_review()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
