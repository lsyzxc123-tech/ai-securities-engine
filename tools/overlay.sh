#!/usr/bin/env bash
# 비공개 저장소(작업 폴더 루트) 위에 이 공개 저장소의 코드(.engine)를 덮는다.
# - 루트 = 비공개 저장소 체크아웃 (장부·프롬프트·규칙·문서). git 저장은 전부 비공개 저장소로 간다.
# - 코드(scripts·tests·dashboard·requirements.txt)는 이 저장소 것을 쓴다. 비공개 쪽에 남은 옛 복사본은 무시한다.
# 출력에는 파일 개수만 찍는다 (공개 로그).
set -euo pipefail
E=.engine
[ -d "$E/scripts" ] || { echo "엔진 코드 없음"; exit 1; }
[ -d .git ] || { echo "비공개 저장소 체크아웃 없음"; exit 1; }
# 비공개 저장소가 추적하는 옛 코드 복사본: 바뀌어도 git 이 모른 척하게 (저장·당겨오기에 끼지 않음)
git ls-files -z -- scripts dashboard requirements.txt 'tests/*.py' | xargs -0 -r git update-index --skip-worktree
rm -rf scripts dashboard
cp -r "$E/scripts" scripts
cp -r "$E/dashboard" dashboard
mkdir -p tests
cp -r "$E/tests/." tests/     # 비공개 쪽에만 있는 시험(실제 장부 값 대조 등)과 시험 자료는 그대로 둔다
cp "$E/requirements.txt" requirements.txt
# 새로 생긴 코드 파일·엔진 폴더·임시 산출물이 비공개 저장소에 올라가지 않게
{
  echo "/.engine/"; echo "/scripts/"; echo "/dashboard/"; echo "/requirements.txt"
  echo "/tests/*"; echo "/depts/"; echo "/site/"; echo "__pycache__/"
} >> .git/info/exclude
echo "코드 덮기 완료: 스크립트 $(find scripts -name '*.py' | wc -l)개"
