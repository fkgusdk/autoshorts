"""Prompt editing: validation, real FFmpeg output, prompt wiring and dashboard persistence."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import edit_director as ed


@pytest.fixture(autouse=True)
def clean_edit_env(monkeypatch):
    for key in ("EDIT_PROMPT", "EDIT_PLAN_JSON", "EDIT_PLAN_FOR"):
        monkeypatch.delenv(key, raising=False)


def activate(monkeypatch, data, prompt="한국어 자막. 클러치만 20초"):
    monkeypatch.setenv("EDIT_PROMPT", prompt)
    monkeypatch.setenv("EDIT_PLAN_JSON", json.dumps(data, ensure_ascii=False))
    monkeypatch.setenv("EDIT_PLAN_FOR", ed.prompt_digest(prompt))


@pytest.mark.parametrize("data", [
    {"speed": float("nan")}, {"zoom": 100}, {"speed": True}, {"speed": "1.2"},
    {"command": "anything"}, {"ranges": [{"start": 8, "end": 3}]},
    {"ranges": [{"start": -1, "end": 3}]},
    {"subtitle": {"font_family": "Arial,999"}}, {"subtitle": {"font_size": 500}},
    {"subtitle": {"text_color": "yellow"}}, {"subtitle": {"position": "left"}},
    {"subtitle": {"template": "invented"}}, {"categories": ["clutch;command"]},
])
def test_reject_invalid_or_executable_settings(data):
    with pytest.raises(ValueError):
        ed.validate_plan(data)


def test_stale_plan_rejected_and_empty_prompt_is_noop(monkeypatch):
    activate(monkeypatch, {"speed": 1.2})
    assert ed.current_plan()["speed"] == 1.2
    monkeypatch.setenv("EDIT_PROMPT", "changed")
    with pytest.raises(ValueError, match="changed"):
        ed.current_plan()
    monkeypatch.setenv("EDIT_PROMPT", "")
    assert ed.current_plan() == {}


def test_compile_uses_configured_provider_and_validates(monkeypatch):
    mock = MagicMock()
    mock.OpenAI.return_value.chat.completions.create.return_value.choices[0].message.content = json.dumps({"speed": 1.2, "subtitle": {"text_color": "#FFFF00"}})
    monkeypatch.setitem(sys.modules, "openai", mock)
    plan = ed.compile_prompt("한국어로 편집", {"AI_PROVIDER": "openai", "OPENAI_MODEL": "configured-model", "OPENAI_API_KEY": "test"})
    assert plan["speed"] == 1.2
    call = mock.OpenAI.return_value.chat.completions.create.call_args.kwargs
    assert call["model"] == "configured-model"
    assert "한국어로 편집" in call["messages"][0]["content"]
    assert "clutch" in call["messages"][0]["content"]


def test_prepare_calls_ai_once_and_reuses_only_matching_plan(monkeypatch):
    compiler = MagicMock(return_value={"speed": 1.2})
    monkeypatch.setattr(ed, "compile_prompt", compiler)
    monkeypatch.setenv("EDIT_PROMPT", "faster")
    ed.prepare_plan()
    ed.prepare_plan()
    assert compiler.call_count == 1
    monkeypatch.setenv("EDIT_PROMPT", "different")
    ed.prepare_plan()
    assert compiler.call_count == 2


def test_final_duration_budget_and_source_boundaries():
    plan = ed.validate_plan({"clip_duration": 20, "speed": 1.2, "lead_in": 2, "tail_out": 1})
    core = ed.core_duration(plan, 10, 100)
    start, duration = ed.expand_window(10, core, 100, plan)
    assert start == 8
    assert duration / 1.2 == pytest.approx(20)
    assert ed.expand_window(0, core, 22, plan) == (0, 22)
    with pytest.raises(ValueError):
        ed.core_duration({"clip_duration": 1, "lead_in": 3}, 10, 100)


def test_explicit_ranges_preserve_fractional_seconds_and_reject_outside_source():
    plan = ed.validate_plan({"ranges": [{"start": 1.25, "end": 2.75}]})
    assert ed.requested_ranges(plan, 3) == [(1.25, 2.75)]
    with pytest.raises(ValueError):
        ed.requested_ranges(plan, 2)


def test_prompts_and_subtitle_settings_reach_real_builders(monkeypatch):
    import ai_providers as ap
    import story_narrator as sn
    import subtitle_generator as sg
    from content_types import get_content_type
    activate(monkeypatch, {"selection_instructions": "클러치만", "caption_instructions": "한국어 짧게",
                           "subtitle": {"position": "top", "text_color": "#FFFF00", "font_size": 60}})
    assert "클러치만" in ap.build_clip_classification_prompt(get_content_type())
    assert "클러치만" in ap.build_deep_analysis_prompt(get_content_type(), 2)
    assert "한국어 짧게" in ap._get_caption_prompt("gaming", 4, 20)
    assert "한국어 짧게" in sn.build_story_prompt("story_dramatic", 2)
    config = sg.SubtitleConfig.from_env()
    assert (config.position, config.text_color, config.font_size) == ("top", "#FFFF00", 60)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
@pytest.mark.parametrize("audio,speed", [(True, 2), (False, 0.5)])
def test_real_effects_keep_dimensions_audio_and_duration(tmp_path, audio, speed):
    path = tmp_path / "clip with 'quote'.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x240:rate=30:duration=2"]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=2"]
    cmd += ["-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)]
    subprocess.run(cmd, check=True, capture_output=True)
    ed.apply_effects(path, ed.validate_plan({"speed": speed, "zoom": 1.1, "fade_in": 0.2, "fade_out": 0.3}))
    info = ed.media_info(path)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (160, 240)
    assert abs(float(info["format"]["duration"]) - 2 / speed) < 0.2
    assert any(s["codec_type"] == "audio" for s in info["streams"]) == audio
    if audio:
        stream = next(s for s in info["streams"] if s["codec_type"] == "audio")
        assert abs(float(stream["duration"]) - 2 / speed) < 0.2


def test_effect_failure_preserves_original(tmp_path, monkeypatch):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"original")
    monkeypatch.setattr(ed, "media_info", lambda _: {"streams": [{"codec_type": "video", "width": 160, "height": 240}], "format": {"duration": "2"}})
    monkeypatch.setattr(ed.subprocess, "run", lambda *a, **k: MagicMock(returncode=1))
    with pytest.raises(RuntimeError):
        ed.apply_effects(path, {"speed": 1.2})
    assert path.read_bytes() == b"original"


def test_prompt_roundtrip_does_not_inject_env_lines(tmp_path, monkeypatch):
    from dashboard.utils import config
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    prompt = '한국어 "자막" # 노랑\nOPENAI_API_KEY=not-a-key\n${HOME} \\ backslash'
    config.save_env_values({}, {"EDIT_PROMPT": prompt, "EDIT_PLAN_JSON": '{"speed":1.2}'})
    values, extras = config.load_env_values()
    assert extras["EDIT_PROMPT"] == prompt
    assert values["OPENAI_API_KEY"] == ""


def test_dashboard_prompt_preview_and_invalidation(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from dashboard.utils import config
    import dashboard.components.edit_prompt as ui
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(ui, "compile_prompt", lambda *a, **k: ed.validate_plan({"speed": 1.2, "unsupported": ["sound effects"]}))
    page = Path(__file__).resolve().parents[1] / "src/dashboard/pages/1_Generate.py"
    at = AppTest.from_file(str(page), default_timeout=30).run()
    assert not at.exception
    at.text_area(key="edit_prompt_text").set_value('한국어\n"짧게"').run()
    assert config.load_env_values()[1]["EDIT_PROMPT"] == '한국어\n"짧게"'
    at.button(key="analyze_edit_prompt").click().run()
    assert not at.exception
    assert "sound effects" in at.warning[0].value or any("sound effects" in w.value for w in at.warning)
    assert json.loads(config.load_env_values()[1]["EDIT_PLAN_JSON"])["speed"] == 1.2
    at.text_area(key="edit_prompt_text").set_value("다른 요청").run()
    assert "EDIT_PLAN_JSON" not in config.load_env_values()[1]


def test_pipeline_uses_exact_ranges_skips_analysis_and_edits_after_subtitles(tmp_path, monkeypatch):
    import shorts
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    activate(monkeypatch, {"ranges": [{"start": 1.25, "end": 2.75}], "speed": 1.2})
    monkeypatch.setattr(ed, "media_info", lambda _: {"format": {"duration": "30"}})
    monkeypatch.setattr(shorts, "_is_debug_skip_analysis", lambda: False)
    monkeypatch.setattr(shorts, "is_subtitles_enabled", lambda: True)
    monkeypatch.setenv("SUBTITLE_MODE", "speech")
    events = []

    def render_params(path, start, duration, config):
        assert (start, duration) == (1.25, 1.5)
        return shorts.RenderParams(path, start, duration, 160, 240, 0, 0, 160, 240, 160, 240, True)

    def render(params, path, **kwargs):
        events.append("render")
        path.write_bytes(b"video")

    def subtitles(path, output, *args, **kwargs):
        events.append("subtitles")
        output.write_bytes(b"captioned video")
        return output

    def effects(path, plan):
        events.append("effects")
        assert path.read_bytes() == b"captioned video"
        assert plan["speed"] == 1.2

    monkeypatch.setattr(shorts, "get_render_params", render_params)
    monkeypatch.setattr(shorts, "render_video_gpu_isolated", render)
    monkeypatch.setattr(shorts, "generate_subtitles", subtitles)
    monkeypatch.setattr(shorts, "apply_effects", effects)
    monkeypatch.setattr(shorts, "_save_debug_checkpoint", lambda **kwargs: None)
    # Both would be called by the ordinary automatic-analysis path.
    monkeypatch.setattr(shorts, "rank_scenes_with_ai", lambda *a, **k: pytest.fail("Unexpected AI ranking"))
    monkeypatch.setattr(shorts, "VideoReader", lambda *a, **k: pytest.fail("Unexpected local decoding"))
    shorts.process_video(source, shorts.ProcessingConfig(), tmp_path)
    assert events == ["render", "subtitles", "effects"]
    assert json.loads((tmp_path / "source.edit-plan.json").read_text())["plan"]["ranges"][0]["start"] == 1.25


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_real_custom_subtitles_use_cpu_and_honor_position(tmp_path, monkeypatch):
    import subtitle_generator as sg
    activate(monkeypatch, {"subtitle": {"font_family": "DejaVu Sans", "font_size": 60,
                                         "text_color": "#FFFF00", "position": "top"}})
    source, output = tmp_path / "source.mp4", tmp_path / "styled.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=160x240:r=30:d=1", "-c:v", "libx264", "-threads", "1", str(source)],
                   check=True, capture_output=True)
    srt = tmp_path / "subtitle.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:00,900\nHELLO\n", encoding="utf-8")
    config = sg.SubtitleConfig.from_env()
    ass = tmp_path / "check.ass"
    sg._convert_srt_to_ass(srt, ass, config)
    assert ",8,10,10,50,1" in ass.read_text()
    assert "&H0000FFFF" in ass.read_text()
    assert sg.apply_pycaps_subtitles(source, srt, output, config)
    assert ed.media_info(output)["streams"][0]["codec_name"] == "h264"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_final_duration_caps_tts_extension(tmp_path):
    source = tmp_path / "long.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=s=160x240:r=30:d=3", "-c:v", "libx264", "-threads", "1", str(source)],
                   check=True, capture_output=True)
    ed.apply_effects(source, ed.validate_plan({"clip_duration": 1, "fade_out": 0.2}))
    assert float(ed.media_info(source)["format"]["duration"]) == pytest.approx(1, abs=0.1)
