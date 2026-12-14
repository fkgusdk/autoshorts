"""Replace only the subtitle burn-in and tagging functions, preserving server CPU changes."""
import ast
from datetime import datetime
from pathlib import Path
import shutil
import subprocess
import sys

FUNCTIONS = {
    "src/subtitle_generator.py": ["_apply_ffmpeg_subtitles"],
    "src/ai_providers.py": ["_create_tagging_completion", "_tag_with_openai", "batch_tag_captions"],
}


def function_spans(source):
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    result = {}
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in result:
                raise ValueError("Duplicate top-level function: " + node.name)
            first = min([node.lineno] + [d.lineno for d in node.decorator_list])
            result[node.name] = (offsets[first - 1], offsets[node.end_lineno])
    return result


def replace_functions(local, incoming, names):
    original, updated = function_spans(local), function_spans(incoming)
    if any(name not in updated for name in names):
        raise ValueError("Incoming hotfix is missing a required function")
    operations = []
    for name in names:
        start, end = updated[name]
        replacement = incoming[start:end]
        if name in original:
            first, last = original[name]
            operations.append((first, last, replacement))
        elif name == "_create_tagging_completion" and "_tag_with_openai" in original:
            first = original["_tag_with_openai"][0]
            operations.append((first, first, replacement + "\n\n"))
        else:
            raise ValueError("Local function is missing; no files changed: " + name)
    for start, end, replacement in sorted(operations, key=lambda op: (op[0], op[1]), reverse=True):
        local = local[:start] + replacement + local[end:]
    compile(local, "hotfix", "exec")
    return local


def apply(ref, check=False):
    root = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"]).decode().strip())
    if Path.cwd().resolve() != root:
        raise ValueError("프로젝트 최상위 디렉터리에서 실행해 주세요.")
    proposals = {}
    for name, functions in FUNCTIONS.items():
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("외부 경로이므로 중단: " + name)
        incoming = subprocess.check_output(["git", "show", f"{ref}:{name}"]).decode("utf-8")
        local = path.read_bytes().decode("utf-8")
        result = replace_functions(local, incoming, functions)
        if result != local:
            proposals[path] = result.encode("utf-8")
    if not proposals:
        print("이미 자막 수정이 적용되어 있습니다.")
        return
    if check:
        print("함수 교체·문법 검사 완료. 적용 예정: " + ", ".join(str(p.relative_to(root)) for p in proposals))
        return
    backup = Path.home() / ("autoshorts-subtitle-backup-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    for path in proposals:
        saved = backup / path.relative_to(root)
        saved.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, saved)
    written = []
    try:
        for path, content in proposals.items():
            written.append(path)
            path.write_bytes(content)
    except Exception:
        for path in written:
            shutil.copy2(backup / path.relative_to(root), path)
        raise
    print("자막 CPU 렌더링·태깅 모델 재시도 수정 완료")
    print("기존 파일 백업: " + str(backup))
    print("Streamlit 재시작 후 다시 생성해 주세요. .env와 다른 함수는 변경하지 않았습니다.")


if __name__ == "__main__":
    try:
        apply(sys.argv[1] if len(sys.argv) > 1 else "FETCH_HEAD", check="--check" in sys.argv[2:])
    except Exception as exc:
        raise SystemExit(str(exc)) from exc
