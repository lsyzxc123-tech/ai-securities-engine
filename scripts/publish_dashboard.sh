#!/usr/bin/env bash
# 암호화된 대시보드(site/index.html)를 공개 저장소에 올린다. GitHub Pages가 그 저장소를 사이트로 보여준다.
set -u
if [ -z "${DASHBOARD_TOKEN:-}" ]; then echo "DASHBOARD_TOKEN 없음 — 게시 생략"; exit 0; fi
if [ ! -f site/index.html ]; then echo "site/index.html 없음 (비밀번호 미설정 등) — 게시 생략"; exit 0; fi
REPO_NAME=$(python -c "import yaml;print(yaml.safe_load(open('firm/dashboard.yaml',encoding='utf-8'))['dashboard_repo'])")
cd site
touch .nojekyll
rm -rf .git
git init -q -b main
git config user.name "hq-bot"
git config user.email "hq-bot@users.noreply.github.com"
git add -A
git commit -qm "대시보드 갱신 $(date -u +%F)"
URL="https://x-access-token:${DASHBOARD_TOKEN}@github.com/${GITHUB_REPOSITORY_OWNER}/${REPO_NAME}.git"
for i in 1 2 3; do
  if git push -q -f "$URL" main; then
    echo "게시 완료: https://${GITHUB_REPOSITORY_OWNER}.github.io/${REPO_NAME}/"
    exit 0
  fi
  echo "게시 실패 ($i/3) — $((i*20))초 후 다시 시도"
  sleep $((i*20))
done
echo "게시 실패 — 저장소 이름(${REPO_NAME})과 DASHBOARD_TOKEN 권한(Contents 읽기·쓰기)을 확인하세요"
exit 1
