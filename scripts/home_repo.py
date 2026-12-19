"""본사 저장소 이름 풀이 (2026-12-02 공개 엔진 분리).

코드·워크플로는 공개 엔진 저장소에서 돌고, 장부·프롬프트·문서는 비공개 저장소(ai-securities)에 있다.
- 본사의 Actions 실행·코드 PR  → 워크플로가 도는 저장소 (GITHUB_REPOSITORY)
- 본사의 장부·Issue·문서 PR    → 비공개 저장소 (STATE_REPOSITORY, 없으면 GITHUB_REPOSITORY)
분리 전처럼 한 저장소에서 돌리면 두 값이 같아 예전과 똑같이 동작한다.
"""
import os

HOME = "ai-securities"


def api_repo(repo: str) -> str:
    """Actions 실행 기록을 읽을 저장소 이름. 본사(HOME)는 지금 워크플로가 도는 저장소."""
    cur = os.environ.get("GITHUB_REPOSITORY", "")
    name = cur.split("/", 1)[1] if "/" in cur else ""
    if repo != HOME:
        # 부서 저장소도 2026-12-02 분리 뒤로는 실행이 '<부서>-engine' 공개 저장소에서 돈다 (비공개 쪽 Actions 는 꺼짐).
        # 엔진에서 돌 때 옛 이름을 그대로 보면 실행 0건 → 실패 0건으로 잘못 보인다.
        return f"{repo}-engine" if name.endswith("-engine") and not repo.endswith("-engine") else repo
    return name or repo


def state_repository() -> str:
    """장부·Issue 가 있는 저장소 (owner/name)."""
    return os.environ.get("STATE_REPOSITORY") or os.environ.get("GITHUB_REPOSITORY", "")


def state_token() -> str:
    """비공개 저장소를 읽는 토큰. 분리 전(한 저장소)에는 GH_TOKEN 그대로."""
    return os.environ.get("STATE_REPO_TOKEN") or os.environ.get("GH_TOKEN", "")
