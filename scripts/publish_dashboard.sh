#!/usr/bin/env bash
# 암호화된 대시보드(site/index.html)를 공개 저장소에 올린다. GitHub Pages가 그 저장소를 사이트로 보여준다.
# 일반 커밋으로 올린다(강제 푸시 없음 — 저장소 규칙이 강제 푸시를 막는다). 내용은 매번 통째로 바꾸되 기록은 이어 붙인다.
set -u
if [ -z "${DASHBOARD_TOKEN:-}" ] && [ -z "${DASHBOARD_REMOTE_URL:-}" ]; then echo "DASHBOARD_TOKEN 없음 — 게시 생략"; exit 0; fi
if [ ! -f site/index.html ]; then echo "site/index.html 없음 (비밀번호 미설정 등) — 게시 생략"; exit 0; fi
REPO_NAME=$(python -c "import yaml;print(yaml.safe_load(open('firm/dashboard.yaml',encoding='utf-8'))['dashboard_repo'])")
# 시험용으로만 DASHBOARD_REMOTE_URL 을 쓴다(토큰이 들어가지 않는 로컬 경로). 실제 실행에서는 설정하지 않는다.
URL="${DASHBOARD_REMOTE_URL:-https://x-access-token:${DASHBOARD_TOKEN:-}@github.com/${GITHUB_REPOSITORY_OWNER:-}/${REPO_NAME}.git}"
SITE_DIR="$(pwd)/site"
START_TS=$(date +%s)   # 이 시각 뒤에 다른 게시가 들어왔으면 그쪽이 더 새 것이다
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

fail_hint() { echo "게시 실패 — 저장소 이름(${REPO_NAME})과 DASHBOARD_TOKEN 권한(Contents 읽기·쓰기)·브랜치 규칙을 확인하세요"; }

for i in 1 2 3; do
  rm -rf "$WORK/repo"
  if git clone -q --depth 1 --branch main "$URL" "$WORK/repo" 2>/dev/null; then
    :
  else
    # 저장소가 비어 있어 main 이 아직 없는 경우만 새로 시작한다. 그 밖의 실패(권한·네트워크)는 재시도.
    if git ls-remote --exit-code "$URL" >/dev/null 2>&1 && ! git ls-remote --exit-code --heads "$URL" main >/dev/null 2>&1; then
      git init -q -b main "$WORK/repo"; git -C "$WORK/repo" remote add origin "$URL"
    else
      echo "게시 저장소 읽기 실패 ($i/3) — $((i*20))초 후 다시 시도"; sleep $((i*20)); continue
    fi
  fi
  cd "$WORK/repo" || exit 1
  # 과거 결과 덮어쓰기 방지: 내가 시작한 뒤 다른 실행이 이미 올렸으면 그쪽이 더 새 것이므로 건너뛴다.
  HEAD_TS=$(git log -1 --format=%ct 2>/dev/null || echo 0)
  if [ "${HEAD_TS:-0}" -gt "$START_TS" ]; then
    echo "게시 건너뜀 — 이 실행이 시작된 뒤 더 새 게시가 이미 올라와 있음"; exit 0
  fi
  find . -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +
  cp -a "$SITE_DIR"/. .
  touch .nojekyll
  git config user.name "hq-bot"
  git config user.email "hq-bot@users.noreply.github.com"
  git add -A
  if git diff --cached --quiet; then echo "게시 내용 변화 없음"; exit 0; fi
  git commit -qm "대시보드 갱신 $(date -u +%F)"
  if git push -q "$URL" HEAD:main; then
    echo "게시 완료: https://${GITHUB_REPOSITORY_OWNER:-}.github.io/${REPO_NAME}/"
    exit 0
  fi
  echo "게시 실패 ($i/3) — $((i*20))초 후 다시 시도(최신 상태를 다시 받아 그 위에 올림)"
  cd "$SITE_DIR/.." || exit 1
  sleep $(( ${PUBLISH_RETRY_SLEEP:-$((i*20))} ))
done
fail_hint
exit 1
