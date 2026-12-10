#!/usr/bin/env bash
# 비공개 저장소 PR 시험 본체 (core-pr-tests.yml 'test' 작업이 부름). 이 작업에는 쓰기 토큰도 상태 쓰기 토큰도 없다.
# - 코드·시험 목록은 이 공개 엔진의 main 것만 쓴다 (PR 이 자기 시험을 약하게 고쳐도 소용없음).
# - PR 쪽에서는 자료(규칙·설정·비공개 시험 자료)만 읽는다. 시험이 PR 쪽 파일을 읽으며 도는 것은 막을 수 없으므로
#   이 작업의 결과(smoke·gate)는 '자기 보고'로만 쓴다. 자동 머지를 정하는 단계 판정(auto-merge-ok)은
#   PR 쪽 파일을 실행하지 않는 별도 작업(judge, tools/core_pr_judge.sh)이 낸다 (2026-12-11 감사: 같은 작업 안에서 판정하면
#   PR 이 넣은 파이썬 모듈·.engine 폴더로 판정 파일을 위조할 수 있었음).
# - 코드 경로(.py·.pth·.sh·.engine 등)를 바꾼 PR 은 시험을 돌리지 않는다 (결과 없음 → 상태 error, 통과로 치지 않음).
# - 결과는 $WORK/<번호>.tests.json 에 종료 코드와 실패한 시험 이름만 적는다. 출력은 quiet.sh 가 임시 파일로만 모은다.
set -u
E="$GITHUB_WORKSPACE/.engine"
: "${WORK:?}"
mapfile -t SMOKE < <(python3 -I "$E/tools/core_pr.py" tests smoke) || exit 2
mapfile -t GATE < <(python3 -I "$E/tools/core_pr.py" tests gate) || exit 2
[ "${#SMOKE[@]}" -gt 0 ] && [ "${#GATE[@]}" -gt 0 ] || { echo "시험 목록 없음"; exit 2; }

# 이 경로가 PR 에서 바뀌었거나 트리에 있으면 시험 자체를 돌리지 않는다 (판정은 judge 작업이 따로 막는다)
UNSAFE_CHANGED='^\.engine(/|$)|\.(py|pth|sh)$|^requirements\.txt$|^\.github/'
UNSAFE_TREE='^\.engine(/|$)|^[^/]+\.(py|pth)$'

python3 -I -c 'import json,sys;[print(t["number"], t["sha"]) for t in json.load(open(sys.argv[1]))]' \
  "$WORK/todo.json" | while read -r n sha; do
  d="$WORK/prs/$n"
  echo "===== PR #$n $sha"
  if [ ! -d "$d/.git" ] || [ "$(git -C "$d" rev-parse HEAD 2>/dev/null)" != "$sha" ]; then
    echo "가져오기 실패 — 결과 없음 (다음 실행에서 다시)"
    continue
  fi
  bad=$( { git -C "$d" diff --name-only origin/main..."$sha" | grep -E "$UNSAFE_CHANGED"
           git -C "$d" ls-tree -r --name-only "$sha" | grep -E "$UNSAFE_TREE"; } 2>/dev/null | sort -u | head -5)
  if [ -n "$bad" ] || [ -e "$d/.engine" ] || [ -L "$d/.engine" ]; then
    echo "코드 경로가 있는 PR — 시험을 돌리지 않음 (자동 머지 금지): $bad"
    printf '{"smoke": null, "gate": null, "skipped": "code_path"}' > "$WORK/$n.tests.json"
    continue
  fi
  (
    cd "$d" || exit 1
    ln -sn "$E" .engine || exit 1
    bash .engine/tools/overlay.sh || { printf '{"smoke": null, "gate": null}' > "$WORK/$n.tests.json"; exit 0; }
    failed="$WORK/$n.failed.txt"; : > "$failed"
    run_all() {   # 시험 명령들을 차례로 돌리고 하나라도 실패하면 1. 실패한 명령은 기록
      local rc=0 c
      for c in "$@"; do
        echo "----- $c"
        timeout 300 $c || { rc=1; echo "$c" >> "$failed"; }
      done
      return $rc
    }
    run_all "${SMOKE[@]}"; smoke=$?
    run_all "${GATE[@]}"; gate=$?
    # 파이썬 -I: 현재 폴더(PR 쪽 파일)의 모듈을 가져오지 않는다
    python3 -I - "$WORK/$n.tests.json" "$smoke" "$gate" "$failed" <<'PY'
import json, sys
out, smoke, gate, failed = sys.argv[1:5]
names = [l.strip().split()[-1] for l in open(failed, encoding="utf-8") if l.strip()]
json.dump({"smoke": int(smoke), "gate": int(gate), "failed": names[:10]}, open(out, "w"))
PY
  )
done
exit 0
