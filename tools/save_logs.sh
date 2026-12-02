#!/usr/bin/env bash
# quiet.sh 가 모은 단계 출력을 비공개 저장소의 actions-logs 가지에 올린다 (main 과 분리 — 장부 저장과 안 부딪힘).
# 실패해도 작업 결과는 바꾸지 않는다 (항상 0 으로 끝남). 공개 로그에는 성공·실패 한 줄만.
set -u
dir="${RUNNER_TEMP:-/tmp}/quiet-logs"
[ -d "$dir" ] || { echo "기록 없음"; exit 0; }
[ -d .git ] || { echo "비공개 저장소 없음 — 기록 저장 생략"; exit 0; }
url=$(git config --get remote.origin.url 2>/dev/null) || { echo "원격 없음 — 생략"; exit 0; }
if [ -n "${LOG_TOKEN:-}" ]; then   # PR 시험: 시험 코드가 도는 동안에는 토큰이 디스크에 없고, 이 단계에만 준다
  hdr="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$LOG_TOKEN" | base64 -w0)"
else
  hdr=$(git config --get-all "http.https://github.com/.extraheader" 2>/dev/null | tail -1)
fi
[ -n "$hdr" ] || { echo "인증 정보 없음 — 기록 저장 생략"; exit 0; }
work="${RUNNER_TEMP:-/tmp}/actions-logs-repo"
rm -rf "$work"
(
  set -e
  G() { git -c "http.https://github.com/.extraheader=$hdr" "$@"; }
  mkdir -p "$work" && cd "$work"
  git init -q -b actions-logs .
  git config user.name "hq-bot"
  git config user.email "hq-bot@users.noreply.github.com"
  git remote add origin "$url"
  wf=$(basename "${GITHUB_WORKFLOW_REF%@*}" 2>/dev/null || echo workflow)
  out="runs/$(date -u +%Y-%m)/${wf%.yml}/$(date -u +%d)-${GITHUB_RUN_ID:-0}-${GITHUB_RUN_ATTEMPT:-1}-${GITHUB_JOB:-job}.log"
  for i in 1 2 3 4; do
    if G fetch -q --depth=1 origin actions-logs 2>/dev/null; then git reset -q --hard FETCH_HEAD; fi
    mkdir -p "$(dirname "$out")"
    cat "$dir"/*.log > "$out" 2>/dev/null || true
    if [ -f "$dir/summary.md" ]; then { echo "===== 실행 요약"; cat "$dir/summary.md"; } >> "$out"; fi
    git add -A
    git commit -qm "실행 기록 ${wf%.yml} ${GITHUB_RUN_ID:-0}" || exit 0
    if G push -q origin HEAD:actions-logs 2>/dev/null; then exit 0; fi
    git reset -q --soft HEAD~1 2>/dev/null || true
    sleep $((i * 5))
  done
  exit 1
) >/dev/null 2>&1 && echo "실행 기록 저장됨 (비공개)" || echo "실행 기록 저장 실패 (작업 결과와 무관)"
rm -rf "$work"
exit 0
