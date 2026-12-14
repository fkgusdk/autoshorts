"""Reference-first semantics, bounded plans, real CPU output, and lightweight entry routing."""
import copy
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import reference_editor as editor
import style_reference as reference


def timeline():
    return {
        "segments": [
            {"start": 0, "end": .8, "speed": 1, "zoom": 1, "freeze": 0, "framing": "fit", "x": .5, "y": .5, "reason": "행동 전 맥락 유지"},
            {"start": 1.2, "end": 1.8, "speed": .5, "zoom": 1.25, "freeze": .2, "framing": "fill", "x": .6, "y": .4, "reason": "반응 때 확대 후 정지"},
        ],
        "captions": [{"start": .15, "end": .7, "text": "(힐끗)", "role": "reaction", "evidence": "원본 0.2초의 시선 이동",
                      "x": .6, "y": .2, "font_size": 52, "font_family": "DejaVu Sans", "color": "#FFFF00",
                      "outline_color": "#000000", "outline": 3, "bold": True, "animation": "pop"}],
        "unrealized": ["인물 추적은 재현하지 못함"], "style_match": "반응 직후 확대와 짧은 반응 자막",
    }


def test_timeline_preserves_event_specific_edits_and_output_caption_times():
    plan = editor.validate_timeline(timeline(), 2)
    assert plan["duration"] == pytest.approx(2.2)
    assert plan["segments"][1]["start"] == 1.2  # dead time actually removed
    assert plan["captions"][0]["evidence"].startswith("원본")
    assert plan["captions"][0]["role"] == "reaction"


@pytest.mark.parametrize("mutator", [
    lambda p: p.update(command="execute"),
    lambda p: p["segments"][0].update(start=-1),
    lambda p: p["segments"][1].update(start=.5),
    lambda p: p["segments"][0].update(end=5),
    lambda p: p["segments"][0].update(zoom=float("nan")),
    lambda p: p["segments"][0].update(speed=True),
    lambda p: p["segments"][0].update(freeze=20),
    lambda p: p["segments"][0].update(filter="arbitrary"),
    lambda p: p["captions"][0].update(end=10),
    lambda p: p["captions"][0].update(evidence=""),
    lambda p: p["captions"][0].update(x=-.1),
    lambda p: p["captions"][0].update(color="red"),
    lambda p: p["captions"][0].update(font_family="Arial,0\\nDialogue:"),
    lambda p: p["captions"][0].update(animation="code"),
    lambda p: p["captions"][0].update(bold=1),
])
def test_invalid_timeline_never_reaches_ffmpeg(mutator):
    data = timeline()
    mutator(data)
    with pytest.raises(ValueError):
        editor.validate_timeline(data, 2)


def test_source_windows_are_bounded_and_distinct():
    windows = {"windows": [{"start": 10, "end": 30, "reason": "설정과 반응이 이어짐"}], "unrealized": []}
    assert editor.validate_windows(windows, 50, 2)["windows"][0]["start"] == 10
    windows["windows"].append({"start": 20, "end": 40, "reason": "overlap"})
    with pytest.raises(ValueError, match="overlap"):
        editor.validate_windows(windows, 50, 2)


def test_ass_animations_and_text_cannot_inject_markup(tmp_path):
    plan = editor.validate_timeline(timeline(), 2)
    plan["captions"][0]["text"] = r"{\pos(1,1)}" + "\n(반응)"
    for animation, expected in (("pop", r"\t("), ("fade", r"\fad("), ("slide", r"\move("), ("none", r"\pos(")):
        plan["captions"][0]["animation"] = animation
        path = tmp_path / "captions.ass"
        editor.write_ass(plan["captions"], path, 720, 1280)
        data = path.read_text()
        assert expected in data
        assert r"{\pos(1,1)}" not in data
        assert "0:00:00.15,0:00:00.70" in data
        assert "｛＼pos(1,1)｝" in data


def test_reference_analysis_is_not_limited_to_presets():
    prompt = reference.analysis_prompt({"has_audio": True})
    assert "editing grammar FIRST" in prompt
    assert "caption_relationship" in prompt
    assert "TEMPLATE_NAMES" not in prompt
    profile = reference.validate_profile({"summary": "반응 중심", "caption_relationship": ["속마음은 상황에서 유추", "실제 대사와 구별"],
                                          "editing_grammar": "뜸 들이기 후 줌", "style_beats": [{"at": 1.2, "role": "reaction"}]})
    assert "실제 대사" in profile["caption_relationship"]
    instruction = editor.timeline_prompt(profile, {"EDIT_PROMPT": "한국어로, 줌은 적게"}, 10, "실수와 반응")
    assert "실제 대사" in instruction and "한국어로, 줌은 적게" in instruction
    assert "FINAL OUTPUT seconds" in instruction and "not a fabricated quote" in instruction
    selection = editor.selection_prompt(profile, {}, 100, 4)
    assert "not generic action rankings" in selection


@pytest.fixture(params=[True, False], ids=["audio", "silent"])
def video(request, tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg required")
    path = tmp_path / "input.mp4"
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=160x240:r=30:d=2"]
    if request.param:
        cmd += ["-f", "lavfi", "-i", "sine=d=2"]
    cmd += ["-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)]
    subprocess.run(cmd, capture_output=True, check=True)
    return path


def test_real_cpu_render_cuts_speed_freeze_and_caption_layer(video, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    plan = editor.validate_timeline(timeline(), 2)
    output = tmp_path / "result.mp4"
    editor.render_timeline(video, plan, output, work, canvas=(160, 240))
    info = editor.media_info(output)
    assert float(info["format"]["duration"]) == pytest.approx(2.2, abs=.15)
    stream = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (stream["width"], stream["height"], stream["codec_name"]) == (160, 240, "h264")
    assert any(s.get("codec_name") == "aac" for s in info["streams"])
    # The last held frames should remain the same, after the time-remapped source segment.
    frames = []
    for timestamp in (1.92, 2.09):
        frames.append(subprocess.check_output(["ffmpeg", "-v", "error", "-ss", str(timestamp), "-i", str(output),
                      "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"]))
    assert all(len(frame) == 160 * 240 for frame in frames)
    assert sum(abs(a - b) for a, b in zip(*frames)) / len(frames[0]) < 3


def test_openai_source_request_contains_asr_and_timed_frames(video, tmp_path, monkeypatch):
    client = MagicMock()
    client.chat.completions.create.return_value.choices[0].message.content = '{"ok":true}'
    module = SimpleNamespace(OpenAI=MagicMock(return_value=client))
    monkeypatch.setitem(sys.modules, "openai", module)
    monkeypatch.setattr(editor, "speech_evidence", lambda *a: {"text": "잠깐만", "segments": [{"start": .1, "end": .7, "text": "잠깐만"}]})
    work = tmp_path / "api"
    work.mkdir()
    result = editor.ask_video(video, "source-only", work, {"AI_PROVIDER": "openai"}, max_frames=3)
    assert result == {"ok": True}
    content = client.chat.completions.create.call_args.kwargs["messages"][0]["content"]
    assert len([v for v in content if v["type"] == "image_url"]) == 3
    assert "NOT continuous motion" in content[0]["text"]
    if any(s.get("codec_type") == "audio" for s in editor.media_info(video)["streams"]):
        assert "잠깐만" in content[0]["text"]


def test_gemini_source_upload_is_deleted_even_on_api_failure(tmp_path, monkeypatch):
    client = MagicMock()
    uploaded = SimpleNamespace(name="upload", state=SimpleNamespace(name="ACTIVE"))
    client.files.upload.return_value = uploaded
    client.models.generate_content.side_effect = RuntimeError("API failed")
    monkeypatch.setitem(sys.modules, "google", SimpleNamespace(genai=SimpleNamespace(Client=MagicMock(return_value=client))))
    monkeypatch.setattr(editor, "media_info", lambda path: {"streams": []})
    with pytest.raises(RuntimeError, match="API failed"):
        editor.ask_video(tmp_path / "video.mp4", "prompt", tmp_path, {"AI_PROVIDER": "gemini"})
    client.files.delete.assert_called_once_with(name="upload")


def test_reference_entry_never_imports_gpu_renderer(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "run.py"
    spec = importlib.util.spec_from_file_location("entry_test", path)
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    mock = MagicMock()
    monkeypatch.setenv("EDIT_REFERENCE_PATH", "reference.mp4")
    monkeypatch.setattr(editor, "main", mock)
    # An attempted import would fail immediately instead of silently loading torch/decord.
    monkeypatch.setitem(sys.modules, "shorts", None)
    entry.main()
    mock.assert_called_once()


def test_end_to_end_source_planning_and_real_export(video, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "gameplay" / "source.mp4"
    source.parent.mkdir()
    shutil.copy2(video, source)
    ref = tmp_path / "style_references" / "ref.mp4"
    ref.parent.mkdir()
    shutil.copy2(video, ref)
    profile = reference.validate_profile({"summary": "반응 확대", "caption_relationship": "시선 이동에 반응 자막"})
    env = {"EDIT_REFERENCE_PATH": str(ref), "AI_PROVIDER": "openai", "SCENE_LIMIT": "1", "EDIT_PROMPT": "한국어"}
    env["EDIT_REFERENCE_FOR"] = reference.profile_key(ref, env)
    env["EDIT_REFERENCE_PROFILE_JSON"] = json.dumps(profile)
    responses = iter([{"windows": [{"start": 0, "end": 2, "reason": "원본의 반응 장면"}], "unrealized": []}, timeline()])
    def ask(path, prompt, work, env, **kwargs):
        assert profile["caption_relationship"] in prompt
        return next(responses)
    monkeypatch.setattr(editor, "ask_video", ask)
    monkeypatch.setattr(editor, "reference_canvas", lambda path: (160, 240))
    manifest = editor.edit_source(source, tmp_path / "generated", env)
    record = manifest["clips"][0]
    assert record["status"] == "complete"
    assert (tmp_path / "generated" / record["output"]).is_file()
    assert record["timeline"]["segments"][1]["zoom"] == 1.25
    assert list((tmp_path / "generated").glob("*.edit.json"))
    assert not list((tmp_path / "generated").glob(".reference-edit-*"))
