#!/usr/bin/env bash
# 비공개 저장소 PR 시험 본체 (core-pr-tests.yml 이 부름). 이 단계에는 토큰이 없다.
# - 코드·시험 목록·단계 판정 코드는 이 공개 엔진의 main 것만 쓴다 (PR 이 자기 시험을 약하게 고쳐도 소용없음).
# - PR 쪽에서는 자료(규칙·설정·비공개 시험 자료)만 읽는다. 4단계 목록은 비공개 저장소 main 의 것.
# - 결과는 $WORK/<번호>.result.json 에 종료 코드만 적는다. 출력은 quiet.sh 가 비공개 기록으로 보낸다.
# - (2026-12-11 보안 최소 수정) 단계 판정은 PR 쪽 파일을 하나도 실행하기 전에 git 만으로 끝낸다. 파이썬은 전부 -I
#   (현재 폴더 = PR 쪽 모듈을 가져오지 않음). 코드 경로(.py·.pth·.sh·피클·.engine 등)가 있는 PR 은 시험을 돌리지 않고
#   자동 머지를 막는다. 판정 기준(4단계 목록·pr_level·smoke·gate 목록)은 그대로다.
set -u
E="$GITHUB_WORKSPACE/.engine"
: "${WORK:?}"
mapfile -t SMOKE < <(python3 -I "$E/tools/core_pr.py" tests smoke) || exit 2
mapfile -t GATE < <(python3 -I "$E/tools/core_pr.py" tests gate) || exit 2
[ "${#SMOKE[@]}" -gt 0 ] && [ "${#GATE[@]}" -gt 0 ] || { echo "시험 목록 없음"; exit 2; }

# 공개 엔진이 덮어쓰는 코드 경로 (tools/overlay.sh 와 같은 범위 + 워크플로)
ENGINE_CODE='^(scripts/|dashboard/|tests/[^/]*\.py$|requirements\.txt$|\.github/)'
# PR 쪽 파일이 실행될 수 있는지는 tools/core_pr_paths.py 가 본다 (바뀐 파일은 자료 확장자만 허용, 트리의 .pyc·.so·링크 등 금지)

run_all() {   # 시험 명령들을 차례로 돌리고 하나라도 실패하면 1
  local rc=0 c
  for c in "$@"; do
    echo "----- $c"
    timeout 300 $c || rc=1
  done
  return $rc
}

python3 -I -c 'import json,sys;[print(t["number"], t["sha"], t["created_at"]) for t in json.load(open(sys.argv[1]))]' \
  "$WORK/todo.json" | while read -r n sha created; do
  d="$WORK/prs/$n"
  echo "===== PR #$n $sha"
  if [ ! -d "$d/.git" ] || [ "$(git -C "$d" rev-parse HEAD 2>/dev/null)" != "$sha" ]; then
    echo "가져오기 실패 — 결과 없음 (다음 실행에서 다시)"
    continue
  fi
  (
    cd "$d" || exit 1
    # 1) 판정 먼저 — PR 쪽 파일을 실행하지 않는다 (git 과 엔진 main 코드만, 파이썬 -I)
    if git show origin/main:ops/level4_paths.txt > "$WORK/$n.rules"; then
      python3 -I "$E/scripts/pr_level.py" --rules "$WORK/$n.rules" --base origin/main --head HEAD \
        --created "$created" --body-file "$WORK/$n.body" --out "$WORK/$n.level.json" \
        --pr "$n" --comment-out "$WORK/$n.comment.md"
      level=$?
      [ -s "$WORK/$n.comment.md" ] && cat "$WORK/$n.comment.md"
    else
      level=2
    fi
    # 코드는 공개 엔진에서만 고친다 (비공개 쪽 코드 복사본은 실행에 안 쓰임 — 덮기로 사라짐). 바꿨으면 자동 머지 금지.
    if changed=$(git -c core.quotepath=false diff --name-only origin/main...HEAD) &&
       unsafe=$(python3 -I "$E/tools/core_pr_paths.py" . origin/main HEAD) &&
       stale=$(git -c core.quotepath=false diff --name-only origin/main HEAD -- 'tests/*.py'); then
      # 엔진에 없어 PR 쪽 사본이 도는 시험 파일이 지금 main 과 다르면(옛 가지 포함) 시험하지 않는다
      unsafe=$(printf '%s\n%s' "$unsafe" "$stale")
      { printf '%s\n' "$changed" | grep -E "$ENGINE_CODE"; printf '%s\n' "$unsafe"; } | grep . > "$WORK/$n.engine_code.txt"
      code_n=$(sort -u "$WORK/$n.engine_code.txt" | grep -c .)
    else
      code_n=-1   # 비교 실패 → 판정에서 error (통과로 치지 않음)
    fi
    [ -e .engine ] || [ -L .engine ] && code_n=$((code_n < 0 ? code_n : code_n + 1))
    [ "$code_n" -gt 0 ] && { echo "코드 경로 $code_n개:"; sort -u "$WORK/$n.engine_code.txt"; }
    record() {   # 결과 기록 (파이썬 -I: PR 쪽 json.py 등을 가져오지 않음)
      python3 -I - "$WORK/$n.level.json" "$WORK/$n.result.json" "$1" "$2" "$level" "$code_n" <<'PY'
import json, sys
lv_file, out, smoke, gate, level, code_n = sys.argv[1:7]
try:
    level4 = bool(json.load(open(lv_file)).get("level4"))
except Exception:
    level4 = True   # 판정 파일이 없으면 엄격한 쪽
level = int(level)
num = lambda v: None if v == "none" else int(v)
json.dump({"smoke": num(smoke), "gate": num(gate), "level": level if level in (0, 1) else 2,
           "level4": level4 or level != 0, "engine_code": int(code_n)}, open(out, "w"))
PY
    }
    # 2) 코드 경로가 있거나 비교에 실패한 PR 은 시험을 돌리지 않는다 (결과 없음 → smoke·gate error, 자동 머지 금지)
    if [ "$code_n" -ne 0 ]; then
      echo "코드 경로가 있는 PR — 시험을 돌리지 않음"
      record none none
      exit 0
    fi
    # 3) 시험 — 판정 결과는 이미 기록됨. 시험 결과만 덧붙인다
    record none none
    ln -sn "$E" .engine || exit 0
    bash .engine/tools/overlay.sh || exit 0
    run_all "${SMOKE[@]}"; smoke=$?
    run_all "${GATE[@]}"; gate=$?
    record "$smoke" "$gate"
  )
done
exit 0
