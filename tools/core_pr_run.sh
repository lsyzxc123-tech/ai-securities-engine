#!/usr/bin/env bash
# 비공개 저장소 PR 시험 본체 (core-pr-tests.yml 이 부름). 이 단계에는 토큰이 없다.
# - 코드·시험 목록·단계 판정 코드는 이 공개 엔진의 main 것만 쓴다 (PR 이 자기 시험을 약하게 고쳐도 소용없음).
# - PR 쪽에서는 자료(규칙·설정·비공개 시험 자료)만 읽는다. 4단계 목록은 비공개 저장소 main 의 것.
# - 결과는 $WORK/<번호>.result.json 에 종료 코드만 적는다. 출력은 quiet.sh 가 비공개 기록으로 보낸다.
set -u
E="$GITHUB_WORKSPACE/.engine"
: "${WORK:?}"
mapfile -t SMOKE < <(python3 "$E/tools/core_pr.py" tests smoke) || exit 2
mapfile -t GATE < <(python3 "$E/tools/core_pr.py" tests gate) || exit 2
[ "${#SMOKE[@]}" -gt 0 ] && [ "${#GATE[@]}" -gt 0 ] || { echo "시험 목록 없음"; exit 2; }

# 공개 엔진이 덮어쓰는 코드 경로 (tools/overlay.sh 와 같은 범위 + 워크플로)
ENGINE_CODE='^(scripts/|dashboard/|tests/[^/]*\.py$|requirements\.txt$|\.github/)'

run_all() {   # 시험 명령들을 차례로 돌리고 하나라도 실패하면 1
  local rc=0 c
  for c in "$@"; do
    echo "----- $c"
    timeout 300 $c || rc=1
  done
  return $rc
}

python3 -c 'import json,sys;[print(t["number"], t["sha"], t["created_at"]) for t in json.load(open(sys.argv[1]))]' \
  "$WORK/todo.json" | while read -r n sha created; do
  d="$WORK/prs/$n"
  echo "===== PR #$n $sha"
  if [ ! -d "$d/.git" ] || [ "$(git -C "$d" rev-parse HEAD 2>/dev/null)" != "$sha" ]; then
    echo "가져오기 실패 — 결과 없음 (다음 실행에서 다시)"
    continue
  fi
  (
    cd "$d" || exit 1
    ln -sfn "$E" .engine
    bash .engine/tools/overlay.sh || { echo '{"smoke": null, "gate": null, "level": 2}' > "$WORK/$n.result.json"; exit 0; }
    run_all "${SMOKE[@]}"; smoke=$?
    run_all "${GATE[@]}"; gate=$?
    if git show origin/main:ops/level4_paths.txt > "$WORK/$n.rules"; then
      python3 "$E/scripts/pr_level.py" --rules "$WORK/$n.rules" --base origin/main --head HEAD \
        --created "$created" --body-file "$WORK/$n.body" --out "$WORK/$n.level.json" \
        --pr "$n" --comment-out "$WORK/$n.comment.md"
      level=$?
      [ -s "$WORK/$n.comment.md" ] && cat "$WORK/$n.comment.md"
    else
      level=2
    fi
    # 코드는 공개 엔진에서만 고친다 (비공개 쪽 코드 복사본은 실행에 안 쓰임 — 덮기로 사라짐). 바꿨으면 자동 머지 금지.
    if changed=$(git diff --name-only origin/main...HEAD); then
      printf '%s\n' "$changed" | grep -E "$ENGINE_CODE" > "$WORK/$n.engine_code.txt"
      code_n=$(wc -l < "$WORK/$n.engine_code.txt")
    else
      code_n=-1   # 비교 실패 → 판정에서 error (통과로 치지 않음)
    fi
    [ "$code_n" -gt 0 ] && { echo "엔진 코드 경로 변경 $code_n개:"; cat "$WORK/$n.engine_code.txt"; }
    python3 - "$WORK/$n.level.json" "$WORK/$n.result.json" "$smoke" "$gate" "$level" "$code_n" <<'PY'
import json, sys
lv_file, out, smoke, gate, level, code_n = sys.argv[1:7]
try:
    level4 = bool(json.load(open(lv_file)).get("level4"))
except Exception:
    level4 = True   # 판정 파일이 없으면 엄격한 쪽
level = int(level)
json.dump({"smoke": int(smoke), "gate": int(gate), "level": level if level in (0, 1) else 2,
           "level4": level4 or level != 0, "engine_code": int(code_n)}, open(out, "w"))
PY
  )
done
exit 0
