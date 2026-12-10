#!/usr/bin/env bash
# 비공개 저장소 PR 의 단계 판정 (core-pr-tests.yml 'judge' 작업이 부름).
# 이 작업에서는 PR 쪽 파일을 하나도 실행하지 않는다:
#   - PR 은 작업 폴더에 풀지 않고(git checkout 없음) 커밋 객체만 받아 git diff 로 읽는다.
#   - 판정 코드는 이 공개 엔진 main 것, 4단계 목록은 비공개 저장소 main 것만 쓴다.
#   - 파이썬은 -I (현재 폴더·스크립트 폴더·환경 변수 경로를 안 씀) 로만 부른다.
# 결과: $WORK/<번호>.judge.json = {"level", "level4", "engine_code"}. 시험(smoke·gate) 결과는 다른 작업(test)이 낸다.
set -u
E="$GITHUB_WORKSPACE/.engine"
: "${WORK:?}"

# 공개 엔진이 덮어쓰는 코드 경로(tools/overlay.sh 범위 + 워크플로) + 비공개 저장소 PR 에 있으면 안 되는 실행 파일
#   .engine 경로: 시험 작업이 이 이름으로 엔진을 연결하므로 PR 이 같은 이름을 가지면 엔진 대신 PR 파일이 돈다
#   .py·.pth·.sh: 파이썬 모듈 가로채기(예: 루트 json.py)·셸 실행. 비공개 저장소에는 코드를 두지 않는다
ENGINE_CODE='^(scripts/|dashboard/|tests/[^/]*\.py$|requirements\.txt$|\.github/)|^\.engine(/|$)|\.(py|pth|sh)$'

python3 -I -c 'import json,sys;[print(t["number"], t["sha"], t["created_at"]) for t in json.load(open(sys.argv[1]))]' \
  "$WORK/todo.json" | while read -r n sha created; do
  d="$WORK/prs/$n"
  echo "===== PR #$n $sha"
  if ! git -C "$d" cat-file -e "$sha^{commit}" 2>/dev/null; then
    echo "가져오기 실패 — 판정 없음 (다음 실행에서 다시)"
    continue
  fi
  (
    cd "$d" || exit 1
    level=2
    if git show origin/main:ops/level4_paths.txt > "$WORK/$n.rules"; then
      python3 -I "$E/scripts/pr_level.py" --rules "$WORK/$n.rules" --base origin/main --head "$sha" \
        --created "$created" --body-file "$WORK/$n.body" --out "$WORK/$n.level.json" \
        --pr "$n" --comment-out "$WORK/$n.comment.md"
      level=$?
      [ -s "$WORK/$n.comment.md" ] && cat "$WORK/$n.comment.md"
    fi
    code_n=-1   # 비교 실패 → 판정에서 error (통과로 치지 않음)
    if changed=$(git diff --name-only origin/main..."$sha") && tree=$(git ls-tree -r --name-only "$sha"); then
      # 바뀐 파일 중 코드 경로 + (바뀌지 않았어도) 트리에 있는 .engine 경로·루트 파이썬 파일
      { printf '%s\n' "$changed" | grep -E "$ENGINE_CODE"
        printf '%s\n' "$tree" | grep -E '^\.engine(/|$)|^[^/]+\.(py|pth)$'; } | sort -u > "$WORK/$n.engine_code.txt"
      code_n=$(grep -c . "$WORK/$n.engine_code.txt")
    fi
    [ "$code_n" -gt 0 ] && { echo "코드 경로 $code_n개 (자동 머지 금지):"; cat "$WORK/$n.engine_code.txt"; }
    python3 -I - "$WORK/$n.level.json" "$WORK/$n.judge.json" "$level" "$code_n" <<'PY'
import json, sys
lv_file, out, level, code_n = sys.argv[1:5]
try:
    level4 = bool(json.load(open(lv_file)).get("level4"))
except Exception:
    level4 = True   # 판정 파일이 없으면 엄격한 쪽
level = int(level)
json.dump({"level": level if level in (0, 1) else 2, "level4": level4 or level != 0, "engine_code": int(code_n)},
          open(out, "w"))
PY
  )
done
exit 0
