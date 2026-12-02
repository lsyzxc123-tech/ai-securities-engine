"""워크플로 마지막 단계: '실패해도 계속' 단계 중 하나라도 실패했으면 실행 전체를 실패로 끝낸다.

continue-on-error 단계는 실패해도 다음 단계(장부 저장·대시보드·알림)가 계속 돌도록 남겨 두고,
대신 맨 끝에서 이 스크립트가 결과를 모아 실행을 '실패'로 표시한다.
→ 알림 워크플로가 실패 경보를 보내고, 주간 요약·2주 점검이 오류로 셀 수 있다.

사용법 (워크플로 마지막 단계)
  - name: 단계 실패 확인
    if: always()
    env:
      STEPS_JSON: ${{ toJSON(steps) }}
    run: python3 scripts/check_steps.py
"""
import json
import os
import sys


def main() -> int:
    steps = json.loads(os.environ.get("STEPS_JSON") or "{}")
    # IGNORE_FAILED: 결과 판정 단계가 '실제로는 성공'이라고 본 단계 id (쉼표 구분, 예: 턴 초과만 된 Claude 단계)
    ignore = {x.strip() for x in (os.environ.get("IGNORE_FAILED") or "").split(",") if x.strip()}
    failed = [k for k, v in steps.items() if (v or {}).get("outcome") == "failure" and k not in ignore]
    if ignore:
        print("결과 판정으로 성공 처리한 단계 (실패로 세지 않음): " + ", ".join(sorted(ignore)))
    if failed:
        print("실패한 단계: " + ", ".join(failed))
        print("일부 단계가 실패해서 실행 전체를 '실패'로 끝냅니다 (다른 단계는 이미 끝까지 실행됨).")
        return 1
    print("실패한 단계 없음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
