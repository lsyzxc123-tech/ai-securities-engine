"""폴더형 대시보드 시험 (2026-11-23). 실행: python tests/dashboard_folders_test.py

저장소에 있는 실제 장부·연구 파일로 새 구역을 만들고 확인한다 (읽기만, 파일을 바꾸지 않음).
"""
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
os.chdir(REPO)
sys.path.insert(0, str(REPO / "scripts"))
import dashboard as D  # noqa: E402

ok = 0


def check(name, cond, info=""):
    global ok
    if not cond:
        print(f"실패: {name} {info}")
        sys.exit(1)
    ok += 1
    print(f"통과: {name}")


NEW = ["floor", "court", "league", "risk", "research", "ops", "devlog"]
for k in NEW:
    v = getattr(D, k)()
    check(f"구역 {k} 오류 없음", isinstance(v, dict) and "error" not in v, str(v)[:200])

c = D.court()
ids = {b["id"]: b for b in c["books"]}
check("법정: 장부 2개 이상", len(ids) >= 2, list(ids))
for b in c["books"]:
    check(f"법정 {b['id']}: 같은 시작 자금", b["curve"][0]["equity"] == c["start_usd"], b["curve"][:1])
    check(f"법정 {b['id']}: 데이터 종류 라벨", b["kind"] in ("섀도", "백테스트", "페이퍼", "실계좌"), b["kind"])
    check(f"법정 {b['id']}: 비용 반영 여부 표시", bool(b["costs"]))
st = json.loads(Path("ledger/gate_state.json").read_text(encoding="utf-8"))
if "live" in ids and st.get("account_ret_pct") is not None:
    check("법정 현행 장부 수익률 = 게이트 상태 수익률", abs(ids["live"]["metrics"]["total_ret_pct"] - st["account_ret_pct"]) < 0.02,
          (ids["live"]["metrics"], st["account_ret_pct"]))
for b in c["books"]:
    if b["kind"] == "백테스트":
        check(f"법정 {b['id']}: 학습/검증 경계 날짜", bool(b["boundary"]))

f = D.floor()
check("플로어: 에이전트 책상", len(f["agents"]) >= 1)
check("플로어: 날짜별 기록", len(f["days"]) >= 1 and all("picks" in d for d in f["days"]))
check("플로어: 확신도 0~1", all(p["conf"] is None or 0 <= p["conf"] <= 1 for d in f["days"] for v in d["picks"].values() for p in v))


# 부서별 손익 귀속·행동 로그 (2026-12-05): 표시 전용, 성과 귀속 리포트와 같은 숫자
import attribution as AT  # noqa: E402
a = D.attrib()
check("귀속: 오류 없음", isinstance(a, dict) and "error" not in a, str(a)[:200])
ref = AT.build()
check("귀속: 성과 귀속 리포트와 같은 부서 표", a["depts"] == ref["depts"] and a["total"] == ref["total"])
lg = D.actlog()
check("행동 로그: 오류 없음", isinstance(lg, dict) and "error" not in lg, str(lg)[:200])
check("행동 로그: 최신순", [x["date"] for x in lg["rows"]] == sorted([x["date"] for x in lg["rows"]], reverse=True))
check("행동 로그: 태그 종류", all(x["tag"] in ("PASS", "VETO", "BUY", "WAIT", "TP", "SL", "TIME", "EXIT") for x in lg["rows"]),
      {x["tag"] for x in lg["rows"]})
import pandas as _pd  # noqa: E402
_b = _pd.read_csv("ledger/shadow_book.csv") if Path("ledger/shadow_book.csv").exists() else _pd.DataFrame()
_g = _pd.read_csv("ledger/gate_log.csv") if Path("ledger/gate_log.csv").exists() else _pd.DataFrame()
if not _b.empty:
    check("행동 로그: 청산 건수 = 장부 청산 건수", sum(x["action"] == "가상 청산" for x in D.DF.actlog(limit=10**9)["rows"])
          == int(((_b["status"] == "closed") & _b["exit_date"].notna()).sum()))
if not _g.empty:
    check("행동 로그: 게이트 판정 건수 = 게이트 기록 건수", sum(x["actor"] == "게이트" for x in D.DF.actlog(limit=10**9)["rows"]) == len(_g))

html = D.assemble(Path("dashboard/template.html").read_text(encoding="utf-8"))
check("화면 코드가 템플릿에 들어감", "__FOLDERS_" not in html and "FolderApp" in html)
check("암호문 자리는 그대로", html.count("/*__PAYLOAD__*/null") == 1)

# 공개 저장소에 평문이 올라가지 않는지: 실제 빌드 결과에 데이터 글자가 없어야 한다
data = D.build("x" * 16)
payload = json.dumps(D.encrypt(json.dumps(data, ensure_ascii=False), "x" * 16))
out = html.replace("/*__PAYLOAD__*/null", payload)
for word in ["value-v1", "주간 손실", "가치투자형", "fwd_pe 1"]:
    in_data = word in json.dumps(data, ensure_ascii=False)
    check(f"평문 노출 없음: {word}", not in_data or word not in out.replace(Path("dashboard/folders.js").read_text(encoding="utf-8"), ""))
check("암호화 방식 그대로 (v1, PBKDF2 310000회)", json.loads(payload)["v"] == 1 and json.loads(payload)["it"] == 310_000)
print(f"\n모두 통과 ({ok}개)")
