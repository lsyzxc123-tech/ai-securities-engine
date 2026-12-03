"""비공개 값 읽기 시험 (가짜 값, 인터넷·AI 없음): python tests/engine_params_test.py"""
import os
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import engine_params as EP  # noqa: E402

os.chdir(tempfile.mkdtemp(prefix="ep-test-"))


def stops(fn):
    try:
        fn()
    except SystemExit as e:
        return e.code
    return None


# 파일 없음 → 기본값으로 돌지 않고 78 로 멈춤
assert stops(lambda: EP.param("a")) == 78
assert stops(lambda: EP.rule("risk", "x")) == 78

Path("firm").mkdir()
Path("firm/engine_params.yaml").write_text("a: 7\nb: 0.25\nc: yes\nd: text\n", encoding="utf-8")
Path("firm/gate_rules.yaml").write_text("risk:\n  x: 1.25\n", encoding="utf-8")
assert EP.param("a") == 7 and EP.param("b") == 0.25
assert EP.rule("risk", "x") == 1.25
assert stops(lambda: EP.param("zzz")) == 78      # 키 없음
assert stops(lambda: EP.param("c")) == 78        # 불리언은 숫자 아님
assert stops(lambda: EP.param("d")) == 78        # 문자열
Path("firm/engine_params.yaml").write_text(": : :\n\t- [", encoding="utf-8")
assert stops(lambda: EP.param("a")) == 78        # 깨진 파일
Path("firm/engine_params.yaml").write_text("- 1\n- 2\n", encoding="utf-8")
assert stops(lambda: EP.param("a")) == 78        # 형식 다름
print("✅ engine_params 시험 통과")
