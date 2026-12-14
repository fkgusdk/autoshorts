"""CPU burn-in, unavailable tagging models, and preservation of server-local patches."""
import ast
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import ai_providers as ap
import subtitle_generator as sg
from edit_director import media_info

spec = importlib.util.spec_from_file_location("subtitle_update", ROOT / "scripts/apply_subtitle_hotfix.py")
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)


class ModelError(Exception):
    def __init__(self, status):
        self.status_code = status


def test_tagging_model_404_retries_working_configured_main_once(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "configured-working-model")
    monkeypatch.setenv("OPENAI_TAGGING_MODEL", "retired-tagging-model")
    client = MagicMock()
    response = object()
    client.chat.completions.create.side_effect = [ModelError(404), response]
    assert ap._create_tagging_completion(client, "tag the captions", 4096) is response
    calls = client.chat.completions.create.call_args_list
    assert [c.kwargs["model"] for c in calls] == ["retired-tagging-model", "configured-working-model"]
    assert all(c.kwargs["messages"][0]["content"] == "tag the captions" for c in calls)


@pytest.mark.parametrize("status", [400, 401, 403, 429, 500])
def test_non_model_errors_do_not_switch_models(monkeypatch, status):
    monkeypatch.setenv("OPENAI_MODEL", "main")
    monkeypatch.setenv("OPENAI_TAGGING_MODEL", "tagger")
    client = MagicMock()
    client.chat.completions.create.side_effect = ModelError(status)
    with pytest.raises(ModelError):
        ap._create_tagging_completion(client, "prompt", 2000)
    assert client.chat.completions.create.call_count == 1


@pytest.mark.parametrize("tagger", ["", "main"])
def test_empty_or_identical_tagging_model_does_not_repeat_failed_request(monkeypatch, tagger):
    monkeypatch.setenv("OPENAI_MODEL", "main")
    monkeypatch.setenv("OPENAI_TAGGING_MODEL", tagger)
    client = MagicMock()
    client.chat.completions.create.side_effect = ModelError(404)
    with pytest.raises(ModelError):
        ap._create_tagging_completion(client, "prompt", 2000)
    client.chat.completions.create.assert_called_once()
    assert client.chat.completions.create.call_args.kwargs["model"] == "main"


def test_batch_tagging_returns_tags_after_dedicated_model_404(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("OPENAI_MODEL", "working-model")
    monkeypatch.setenv("OPENAI_TAGGING_MODEL", "old-model")
    response = SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(
        {"captions": [{"index": 1, "tagged_words": [{"word": "놀랐다", "tags": ["emotion"]}], "emojis": []}]})))])
    client = MagicMock()
    client.chat.completions.create.side_effect = [ModelError(404), response]
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=lambda **kwargs: client))
    result = ap.batch_tag_captions([ap.Caption(0, 1, "놀랐다")])
    assert result["놀랐다"].success
    assert result["놀랐다"].emotion_words == ["놀랐다"]


@pytest.fixture(params=[True, False], ids=["audio", "silent"])
def source(request, tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg required")
    path = tmp_path / "video's [input].mp4"
    command = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=160x240:r=30:d=1"]
    if request.param:
        command += ["-f", "lavfi", "-i", "sine=d=1"]
    command += ["-c:v", "libx264", "-threads", "1", "-c:a", "aac", str(path)]
    subprocess.run(command, check=True, capture_output=True)
    return path


@pytest.mark.parametrize("custom", [False, True])
def test_fallback_really_burns_captions_without_gpu_or_cq(source, tmp_path, monkeypatch, custom):
    # The fallback must not query a stale/changed edit plan to choose an encoder.
    monkeypatch.setattr(sg, "subtitle_overrides", lambda: pytest.fail("Unexpected encoder rewrite through subtitle overrides"))
    output = tmp_path / "output.mp4"
    srt = tmp_path / "captions.srt"
    srt.write_text("1\n00:00:00,100 --> 00:00:00,900\nHELLO\n", encoding="utf-8")
    config = sg.SubtitleConfig(font_family="DejaVu Sans", font_size=120 if custom else 80, position="top" if custom else "bottom")
    assert sg._apply_ffmpeg_subtitles(source, srt, output, config)
    info = media_info(output)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert video["codec_name"] == "h264"
    assert video["pix_fmt"] == "yuv420p"
    assert float(info["format"]["duration"]) == pytest.approx(1, abs=.15)
    frame = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", "0.4", "-i", str(output), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
    assert max(frame) > 100  # white caption pixels actually present on black footage
    assert not list(tmp_path.glob(".autoshorts-subtitles-*"))


def test_burn_in_failure_does_not_report_or_replace_stale_output(tmp_path, monkeypatch):
    source = tmp_path / "missing.mp4"
    srt = tmp_path / "captions.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHELLO\n")
    output = tmp_path / "old.mp4"
    output.write_bytes(b"previous output")
    monkeypatch.setattr(sg.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1, stderr="ffmpeg failure"))
    assert not sg._apply_ffmpeg_subtitles(source, srt, output, sg.SubtitleConfig())
    assert output.read_bytes() == b"previous output"


def test_update_changes_only_named_functions_and_is_repeatable():
    local = ('# CPU fixes retained\nfrom __future__ import annotations\n'
             'def transcribe_audio():\n    return "cpu-only"\n\n'
             'def _apply_ffmpeg_subtitles():\n    return "old cq rewrite"\n\n'
             'def user_function():\n    return "do not touch"\n')
    incoming = 'def _apply_ffmpeg_subtitles():\n    return "fixed CPU burn-in"\n'
    patched = update.replace_functions(local, incoming, ["_apply_ffmpeg_subtitles"])
    assert 'return "cpu-only"' in patched and 'return "do not touch"' in patched
    assert 'return "fixed CPU burn-in"' in patched
    assert update.replace_functions(patched, incoming, ["_apply_ffmpeg_subtitles"]) == patched


def test_update_inserts_helper_before_tagging_without_duplicate_definitions():
    local = 'import os\ndef _tag_with_openai(prompt):\n    return None\ndef batch_tag_captions(captions):\n    return {}\n'
    incoming = (ROOT / "src/ai_providers.py").read_text()
    names = update.FUNCTIONS["src/ai_providers.py"]
    result = update.replace_functions(local, incoming, names)
    functions = [n.name for n in ast.parse(result).body if isinstance(n, ast.FunctionDef)]
    assert functions.count("_create_tagging_completion") == 1
    assert functions.index("_create_tagging_completion") < functions.index("_tag_with_openai")
    assert update.replace_functions(result, incoming, names) == result
