"""The server update must preserve unrelated CPU fixes and stop before any conflicting writes."""
import importlib.util
from pathlib import Path
import subprocess

import pytest

script = Path(__file__).resolve().parents[1] / "scripts/apply_reference_first.py"
spec = importlib.util.spec_from_file_location("reference_update", script)
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    def git(*args):
        return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL).decode().strip()
    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    (root / "src").mkdir()
    initial = "CPU = 1\n" + "# context\n" * 30 + "REFERENCE = 1\n"
    (root / "src/shorts.py").write_text(initial)
    (root / "requirements.txt").write_text("server-custom-dependencies\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (root / "src/shorts.py").write_text(initial.replace("REFERENCE = 1", "REFERENCE = 2"))
    (root / "src/reference_editor.py").write_text("NEW_RENDERER = True\n")
    git("add", ".")
    git("commit", "-qm", "feature")
    incoming = git("rev-parse", "HEAD")
    (root / "src/shorts.py").write_text(initial)
    (root / "src/reference_editor.py").unlink()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(update, "FILES", ["src/reference_editor.py", "src/shorts.py"])
    return root, home, base, incoming


def test_update_preserves_cpu_changes_and_backs_up(repo):
    root, home, base, incoming = repo
    path = root / "src/shorts.py"
    local = path.read_text().replace("CPU = 1", "CPU = 7")
    path.write_text(local)
    update.synchronize(incoming, base)
    result = path.read_text()
    assert "CPU = 7" in result and "REFERENCE = 2" in result
    assert (root / "src/reference_editor.py").read_text() == "NEW_RENDERER = True\n"
    assert (root / "requirements.txt").read_text() == "server-custom-dependencies\n"
    assert next(home.glob("*/src/shorts.py")).read_text() == local
    update.synchronize(incoming, base)  # reapplying produces the same merge
    assert path.read_text() == result


def test_conflict_stops_before_any_source_file_changes(repo):
    root, home, base, incoming = repo
    path = root / "src/shorts.py"
    local = path.read_text().replace("REFERENCE = 1", "REFERENCE = 9")
    path.write_text(local)
    with pytest.raises(ValueError, match="충돌"):
        update.synchronize(incoming, base)
    assert path.read_text() == local
    assert not (root / "src/reference_editor.py").exists()
    assert list(home.glob("*/src/shorts.py.conflict"))


def test_update_check_does_not_write(repo):
    root, home, base, incoming = repo
    before = (root / "src/shorts.py").read_bytes()
    update.synchronize(incoming, base, check=True)
    assert (root / "src/shorts.py").read_bytes() == before
    assert not (root / "src/reference_editor.py").exists()
    assert not list(home.iterdir())
