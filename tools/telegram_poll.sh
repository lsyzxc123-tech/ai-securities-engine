#!/usr/bin/env bash
# 비공개 저장소 reports/텔레그램/ 에 새로 올라온 보고를 텔레그램으로 보낸다.
# 예전에는 'push' 로 바로 돌았지만, 보고는 비공개 저장소에 올라오고 워크플로는 여기서 돌아 push 를 못 받는다.
# 그래서 마지막으로 처리한 커밋을 비공개 저장소의 refs/engine/telegram-report 에 적어 두고, 그 뒤 새 파일만 보낸다.
set -u
REF=refs/engine/telegram-report
if [ "${EVENT:-}" = "workflow_dispatch" ]; then        # 수동: 가장 최근 보고 1개 다시 보내기 (예전과 같음)
  files=$(ls -1 reports/텔레그램/*.md 2>/dev/null | sort | tail -1)
else
  head=$(git rev-parse HEAD)
  last=""
  if git fetch -q origin "+$REF:$REF" 2>/dev/null; then last=$(git rev-parse -q --verify "$REF" || true); fi
  if [ -z "$last" ] || ! git cat-file -e "$last" 2>/dev/null; then
    git push -q -f origin "$head:$REF"; echo "처음 실행 — 기준 커밋만 적음"; exit 0
  fi
  files=$(git -c core.quotepath=off diff --name-only --diff-filter=AM "$last" "$head" -- 'reports/텔레그램/')
  git push -q -f origin "$head:$REF" || { echo "기준 커밋 적기 실패 — 중복 발송을 막으려고 보내지 않음"; exit 1; }
fi
[ -z "$files" ] && { echo "보낼 파일 없음"; exit 0; }
rc=0
while IFS= read -r f; do python3 scripts/telegram_report.py "$f" || rc=1; done <<< "$files"
exit $rc
