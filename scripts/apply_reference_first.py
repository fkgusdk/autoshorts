"""Apply the reference-first update while preserving local server changes.

Usage: git show FETCH_HEAD:scripts/apply_reference_first.py | python - FETCH_HEAD
All merges and Python syntax checks finish before any project file is changed.
"""
from datetime import datetime
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

BASELINE = "0f0c0009ce2970fc07f73cc5dd92795c48210e09"
FILES = [
    "run.py", "src/style_reference.py", "src/reference_editor.py", "src/shorts.py", "src/media_inputs.py",
    "src/dashboard/pages/1_Generate.py", "src/dashboard/components/edit_prompt.py",
    "src/dashboard/components/reference_inputs.py", "docs/REFERENCE_STYLE_EDITING.md",
    "tests/test_style_reference.py", "tests/test_reference_editor.py", "tests/test_reference_update.py", "scripts/apply_reference_first.py",
]


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def synchronize(ref, base=None, check=False):
    base = base or BASELINE
    root = Path(git("rev-parse", "--show-toplevel").decode().strip())
    if Path.cwd().resolve() != root:
        raise ValueError("프로젝트 최상위 디렉터리에서 실행해 주세요.")
    proposed, conflicts = {}, {}
    with tempfile.TemporaryDirectory(prefix="autoshorts-merge-") as directory:
        for name in FILES:
            incoming = git("show", f"{ref}:{name}")
            path = root / name
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise ValueError(f"외부 경로/심볼릭 링크여서 중단: {name}")
            local = path.read_bytes() if path.exists() else None
            if local == incoming:
                continue
            try:
                original = git("show", f"{base}:{name}")
            except subprocess.CalledProcessError:
                original = None
            # Recognize the unchanged pre-normalization reference module too.
            legacy = False
            if name == "src/style_reference.py" and local is not None:
                import hashlib
                blob = hashlib.sha1(b"blob " + str(len(local)).encode() + b"\0" + local).hexdigest()
                legacy = blob == "131f75953f578724dfef96c839cf71c1f5b4ae6b"
            if local is None or local == original or legacy:
                merged = incoming
            elif original is None:
                conflicts[name] = incoming
                continue
            else:
                work = Path(directory)
                for label, data in (("local", local), ("base", original), ("incoming", incoming)):
                    (work / label).write_bytes(data)
                result = subprocess.run(["git", "merge-file", "-p", str(work / "local"), str(work / "base"), str(work / "incoming")], capture_output=True)
                if result.returncode:
                    conflicts[name] = result.stdout or incoming
                    continue
                merged = result.stdout
            if name.endswith(".py"):
                compile(merged, name, "exec")
            proposed[name] = merged
    if not proposed and not conflicts:
        print("이미 모두 적용되어 있습니다.")
        return
    backup = Path.home() / ("autoshorts-reference-first-backup-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    if conflicts:
        for name, data in conflicts.items():
            destination = backup / (name + ".conflict")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        raise ValueError("기존 수정과 충돌하여 프로젝트 파일을 바꾸지 않았습니다: " + ", ".join(conflicts) + "\n검토 파일: " + str(backup))
    if check:
        print("병합·문법 검사 완료. 적용 예정: " + ", ".join(proposed))
        return
    existed, written = [], []
    for name in proposed:
        path = root / name
        if path.exists():
            saved = backup / name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, saved)
            existed.append(name)
    try:
        for name, data in proposed.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            written.append(name)
            path.write_bytes(data)
    except Exception:
        for name in written:
            path = root / name
            if name in existed:
                shutil.copy2(backup / name, path)
            elif path.exists():
                path.unlink()
        raise
    print(f"참고 우선 편집 적용 완료: {len(proposed)}개 파일")
    print("기존 수정 보존 / 백업: " + str(backup))
    print("Streamlit을 재시작한 뒤 ‘참고 스타일 분석’을 다시 실행해 주세요.")


if __name__ == "__main__":
    try:
        synchronize(sys.argv[1] if len(sys.argv) > 1 else "FETCH_HEAD", check="--check" in sys.argv[2:])
    except Exception as exc:
        raise SystemExit(str(exc)) from exc
