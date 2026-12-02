"""Actions 사용 시간 감시(scripts/actions_usage_watch.py) 시험 — 네트워크 없이 가짜 API 응답으로."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import actions_usage_watch as W  # noqa: E402

fails = 0


def ok(cond, name):
    global fails
    print(("✅ " if cond else "❌ ") + name)
    if not cond:
        fails += 1


def run(i, start="2026-12-01T00:00:00Z", end="2026-12-01T00:00:30Z", **kw):
    r = {"id": i, "status": "completed", "conclusion": "success", "run_started_at": start, "updated_at": end, "run_attempt": 1}
    r.update(kw)
    return r


def job(start, end, labels=("ubuntu-latest",)):
    return {"started_at": start, "completed_at": end, "labels": list(labels)}


# 1) 작업별 올림: 30초 작업 3개 = 3분 (실행 전체 30초여도)
r = run(1)
jobs = [job("2026-12-01T00:00:00Z", "2026-12-01T00:00:30Z")] * 3
ok(W.run_minutes(r, jobs) == 3, "작업별 올림 (30초×3 = 3분)")
# 2) 61초 = 2분
ok(W.run_minutes(r, [job("2026-12-01T00:00:00Z", "2026-12-01T00:01:01Z")]) == 2, "61초는 2분")
# 3) 건너뛴 작업(시간 없음)·0초 = 0
ok(W.run_minutes(r, [job(None, None), job("2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z")]) == 0, "시간 없는 작업 0분")
# 4) self-hosted 제외
ok(W.run_minutes(r, [job("2026-12-01T00:00:00Z", "2026-12-01T00:05:00Z", ("self-hosted", "linux"))]) == 0, "self-hosted 제외")
# 5) 작업 목록 못 읽으면 실행 전체 경과 × 시도 (최소 1분)
ok(W.run_minutes(run(2, run_attempt=2), None) == 2, "작업 목록 없음 → 실행 경과 대체 (1분×2시도)")
# 6) 건너뛴 실행·진행 중 실행 0
ok(W.run_minutes(run(3, conclusion="skipped"), jobs) == 0, "skipped 실행 0분")
ok(W.run_minutes(run(4, status="in_progress"), jobs) == 0, "진행 중 실행 0분")


# 7) 저장소 합계 + 공개 저장소는 None
def fake_get(private=True, fail_jobs=False):
    def get(url, token):
        if url.endswith("/repos/o/r"):
            return {"private": private}
        if "/actions/runs?" in url:
            return {"workflow_runs": [run(10), run(11, conclusion="skipped"), run(12, start="2026-12-01T00:00:00Z", end="2026-12-01T00:04:10Z")]}
        if "/jobs" in url:
            if fail_jobs:
                raise OSError("x")
            return {"jobs": [job("2026-12-01T00:00:00Z", "2026-12-01T00:00:30Z")] * 2}
        raise AssertionError(url)
    return get


ok(W.repo_minutes("o", "r", "t", "2026-12-01", get=fake_get()) == 4, "저장소 합계 (2실행×작업2개×1분, skipped 제외)")
ok(W.repo_minutes("o", "r", "t", "2026-12-01", get=fake_get(private=False)) is None, "공개 저장소는 셈하지 않음")
ok(W.repo_minutes("o", "r", "t", "2026-12-01", get=fake_get(fail_jobs=True)) == 1 + 5, "작업 못 읽으면 실행 경과로 대체 (1+5분)")

# 8) 알림 문구
ok(W.message({"a": 1499}, [], "2026-12") is None, "1,499분은 알림 없음")
m = W.message({"a": 1000, "b": 500}, [], "2026-12")
ok(m is not None and "1500분" in m and "⚠️" in m, "1,500분 이상 경고")
m = W.message({"a": 2000}, [], "2026-12")
ok(m is not None and "🛑" in m, "2,000분 이상 한도 초과 문구")
m = W.message({"a": 10}, ["chart-ai"], "2026-12")
ok(m is not None and "chart-ai" in m, "못 읽은 저장소 있으면 숫자 작아도 알림")

# 9) API 비용 알림 (상한 $40, 80% = $32)
ok(W.api_message({"total": 31.99, "items": {}}, 40, "2026-12") is None, "API $31.99/$40 알림 없음")
m = W.api_message({"total": 32.0, "items": {"차트 AI": 30.0, "본사 운영": 2.0}, "notes": []}, 40, "2026-12")
ok(m is not None and "⚠️" in m and "80%" in m and "차트 AI" in m, "API 80% 경고")
m = W.api_message({"total": 41.0, "items": {}, "notes": ["실적 발표 AI 비용 못 읽음"]}, 40, "2026-12")
ok(m is not None and "🛑" in m and "실적 발표 AI" in m, "API 100% 문구 + 못 읽은 부서 표시")


# 10) 실제 계산 연결: 가짜 저장소 폴더에서 budget.api_costs 를 불러 합계가 맞는지
import json, os, tempfile  # noqa: E401,E402
root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as td:
    t = Path(td)
    (t / "ops").mkdir(); (t / "firm").mkdir(); (t / "ledger").mkdir()
    (t / "ops/autoloop.json").write_text(json.dumps({"monthly_api_cap_usd": 10}), encoding="utf-8")
    (t / "firm/dashboard.yaml").write_text("prices_per_mtok:\n  m: {input: 1.0, output: 2.0}\n", encoding="utf-8")
    (t / "ledger/api_usage.csv").write_text("timestamp_utc,model,input_tokens,output_tokens\n"
                                            "2026-12-02T00:00:00Z,m,4000000,1000000\n2026-11-30T00:00:00Z,m,9000000,0\n", encoding="utf-8")
    (t / "depts/chart-ai/results").mkdir(parents=True)
    (t / "depts/chart-ai/results/api_usage.csv").write_text("date,cost_usd\n2026-12-01,3.0\n", encoding="utf-8")
    cwd = os.getcwd(); os.chdir(t)
    try:
        log, msg = W.api_check("2026-12")
    finally:
        os.chdir(cwd)
ok("$9.00" in log and msg is not None and "90%" in msg and "실적 발표 AI" in msg,
   f"api_check 연결 (본사 $6 + 차트 $3 = $9 / $10, earnings 못 읽음 표시) — {log}")

print(f"\n실패 {fails}건")
sys.exit(1 if fails else 0)
