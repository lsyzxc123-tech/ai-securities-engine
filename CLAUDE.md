# CLAUDE.md — 공개 엔진 저장소

이 저장소는 **공개**다. 규칙 원본은 비공개 저장소 `ai-securities` 의 `CLAUDE.md`·`.claude/rules/` 이고, 여기서도 그대로 따른다 (승인 4단계 포함).

공개 저장소라서 추가로 지킬 것:
- 장부·잔고·포지션·프롬프트·사전 등록·한도 숫자·실전 전환 조건을 코드, 주석, 시험 자료, 커밋 메시지, PR 제목·본문·댓글, Issue 에 적지 않는다. 필요하면 비공개 저장소 문서를 가리키는 말만 쓴다.
- Issue 는 여기 만들지 않는다 (비공개 저장소에 만든다). PR 본문은 무엇을 왜 바꿨는지만 적고 수치·종목은 뺀다.
- 워크플로 단계는 기본 셸 `tools/quiet.sh` 를 그대로 쓴다. `shell: bash` 로 바꿔 출력을 공개 로그에 내보내지 않는다. `GITHUB_STEP_SUMMARY`·artifact 업로드도 쓰지 않는다.
- `pull_request_target` 금지. 서드파티 action 은 커밋 SHA 로 고정. `permissions` 는 읽기만 (쓰기는 비공개 저장소 토큰으로 비공개 저장소에만).
- `tools/`·`.github/` 변경은 전부 4단계 (`.github/level4_extra.txt`).
- 커밋 작성자 메일은 noreply 주소만 쓴다.
- 시험 자료(`tests/fixtures/`)는 비공개 저장소에 둔다.
