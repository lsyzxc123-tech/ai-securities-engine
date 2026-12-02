"""점검관 1회 비용 기록·상한 확인.

  python3 scripts/autoloop/cost.py check            점검관이 비용 초과로 멈춰 있으면 종료 코드 1
  python3 scripts/autoloop/cost.py record <파일> [inspector|researcher]
        claude-code-action 실행 결과(execution_file)에서 비용을 읽어 ledger/autoloop_cost.csv 에 기록
        점검관: 1회 상한 cost_cap_usd(기본 $1) 초과 → 경보 + inspector_paused
        연구원: 실험 1회(여러 단계 합계) 상한 research.cost_cap_usd(기본 $2) 초과 → 경보 + researcher_paused,
                종료 코드 3 (워크플로가 다음 단계를 건너뜀)
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoloop import common as C  # noqa: E402

LOG = Path("ledger/autoloop_cost.csv")


def read_cost(p: Path) -> tuple[float | None, int | None]:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None, None
    items = data if isinstance(data, list) else [data]
    for it in reversed(items):
        if isinstance(it, dict) and "total_cost_usd" in it:
            return float(it["total_cost_usd"]), it.get("num_turns")
    return None, None


def main() -> int:
    st = C.load_state()
    if sys.argv[1] == "check":
        why = C.paused(st, sys.argv[2] if len(sys.argv) > 2 else "inspector")
        if why:
            print(why)
            return 1
        return 0
    job = sys.argv[3] if len(sys.argv) > 3 else "inspector"
    cost, turns = read_cost(Path(sys.argv[2])) if len(sys.argv) > 2 and sys.argv[2] else (None, None)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    new = not LOG.exists()
    with LOG.open("a", encoding="utf-8") as f:
        if new:
            f.write("timestamp_utc,job,cost_usd,turns\n")
        f.write(f"{C.now_utc():%Y-%m-%d %H:%M},{job},{'' if cost is None else round(cost, 4)},{turns or ''}\n")
    rc = 0
    if job == "researcher":
        cur = st["research"].setdefault("current", {})
        total = float(cur.get("cost_usd") or 0) + (cost or 0)
        cur["cost_usd"] = round(total, 4)
        cap = float(st["research"].get("cost_cap_usd", 2.0))
        name, flag = "연구원 실험 1회", "researcher_paused"
    else:
        total, cap = cost or 0, float(st.get("cost_cap_usd", 1.0))
        name, flag = "점검관 1회", "inspector_paused"
    if cost is None:
        st[flag] = "비용 기록 없음 (확인 필요)"
        C.log(st, f"{name} 비용을 읽지 못함 — 정지")
        C.send(f"⚠️ {name} 비용을 읽지 못했어요. 안전을 위해 멈춥니다 (ops/autoloop.json 의 {flag} 를 지우면 재개).")
        rc = 3
    elif total > cap:
        st[flag] = f"{name} 비용 ${total:.2f} 가 상한 ${cap:.2f} 초과"
        C.log(st, st[flag])
        C.send(f"⚠️ {name} 비용 ${total:.2f} 가 상한 ${cap:.2f} 을 넘었어요. 다음 단계와 다음 실행을 멈춥니다 "
               f"(ops/autoloop.json 의 {flag} 를 지우면 재개).")
        rc = 3
    else:
        C.log(st, f"{name} 비용 ${total:.2f} (상한 ${cap:.2f})")
    C.save_state(st)
    C.commit_push([str(C.STATE), str(LOG)], "chore(autoloop): 비용 기록")
    return rc if job == "researcher" else 0


if __name__ == "__main__":
    sys.exit(main())
