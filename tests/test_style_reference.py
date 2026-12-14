"""Reference-style transfer without GPU models or paid API calls."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import edit_director as ed
import media_inputs as media
import style_reference as ref


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in ("EDIT_PROMPT", "EDIT_PLAN_FOR", "EDIT_PLAN_JSON", "EDIT_SOURCE_PATH",
                "EDIT_REFERENCE_PATH", "EDIT_REFERENCE_FOR", "EDIT_REFERENCE_PROFILE_JSON"):
        monkeypatch.delenv(key, raising=False)


def profile():
    return {"summary": "노란색 하단 자막", "caption_style": "짧은 상황 자막",
            "pacing": "빠른 화면 전환", "effects": "고정 확대",
            "suggested_plan": {"subtitle": {"text_color": "#FFFF00", "position": "bottom"},
                               "zoom": 1.1, "caption_instructions": "짧은 한국어 상황 자막"},
            "unsupported": ["클립 내부 점프컷"], "limitations": []}


def reference_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "style_references"
    folder.mkdir(exist_ok=True)
    path = folder / "reference.mp4"
    path.write_bytes(b"reference-only")
    env = {"AI_PROVIDER": "openai", "OPENAI_MODEL": "vision-model", "EDIT_REFERENCE_PATH": str(path)}
    env["EDIT_REFERENCE_FOR"] = ref.profile_key(path, env)
    env["EDIT_REFERENCE_PROFILE_JSON"] = json.dumps(profile(), ensure_ascii=False)
    return env, path


@pytest.mark.parametrize("value", ["https://youtu.be/abcdefghijk", "https://www.youtube.com/watch?v=abcdefghijk&list=ignored",
                                   "https://youtube.com/shorts/abcdefghijk", "https://m.youtube.com/live/abcdefghijk"])
def test_youtube_links(value):
    assert media.youtube_url(value) == "https://www.youtube.com/watch?v=abcdefghijk"


@pytest.mark.parametrize("value", ["file:///etc/passwd", "http://localhost/test", "https://example.com/video.mp4",
    "https://youtube.com.evil.invalid/watch?v=abcdefghijk", "https://youtube.com/playlist?list=x",
    "https://user:password@youtube.com/watch?v=abcdefghijk", "https://youtu.be/invalid"])
def test_bad_links(value):
    with pytest.raises(ValueError):
        media.youtube_url(value)


def test_reference_cannot_supply_source_timestamps_or_categories():
    for key, value in (("ranges", [{"start": 1, "end": 10}]), ("categories", ["funny"]), ("clip_count", 3)):
        data = profile()
        data["suggested_plan"][key] = value
        with pytest.raises(ValueError):
            ref.validate_profile(data)


@pytest.mark.parametrize("effects,expected", [
    ("고정 줌", "고정 줌"),
    (["고정 줌", "페이드"], "고정 줌\n페이드"),
    ({"zoom": "느린 확대", "fade": "끝부분"}, "zoom: 느린 확대\nfade: 끝부분"),
    ([{"type": "zoom", "time": 1.5}], "type: zoom\ntime: 1.5"),
    (None, ""),
])
def test_description_response_shapes_normalized(effects, expected):
    data = profile()
    data["effects"] = effects
    checked = ref.validate_profile(data)
    assert checked["effects"] == expected
    assert checked["suggested_plan"]["zoom"] == 1.1
    assert ref.validate_profile(checked) == checked


def test_long_descriptions_are_limited_with_visible_notice():
    data = profile()
    data["effects"] = "가" * 3000
    checked = ref.validate_profile(data)
    assert len(checked["effects"]) == 2000
    assert checked["effects"].endswith("…")
    assert any("effects" in x and "앞부분" in x for x in checked["limitations"])
    assert ref.validate_profile(checked) == checked


def test_string_and_object_warning_lists_are_normalized():
    data = profile()
    data["unsupported"] = "이벤트별 줌"
    data["limitations"] = [{"sampling": "프레임 샘플만 사용"}, None]
    checked = ref.validate_profile(data)
    assert checked["unsupported"] == ["이벤트별 줌"]
    assert checked["limitations"] == ["sampling: 프레임 샘플만 사용"]


def test_description_normalization_does_not_allow_executable_settings():
    data = profile()
    data["effects"] = ["정상 설명"]
    data["suggested_plan"]["command"] = "do not execute"
    with pytest.raises(ValueError):
        ref.validate_profile(data)
    data["suggested_plan"].pop("command")
    data["suggested_plan"]["zoom"] = "1.1"
    with pytest.raises(ValueError):
        ref.validate_profile(data)


def test_pathologically_nested_descriptions_rejected():
    data = profile()
    data["effects"] = [[[[[["too deep"]]]]]]
    with pytest.raises(ValueError, match="deeply"):
        ref.validate_profile(data)


def test_user_overrides_reference(tmp_path, monkeypatch):
    env, _ = reference_env(tmp_path, monkeypatch)
    model = MagicMock()
    model.OpenAI.return_value.chat.completions.create.return_value.choices[0].message.content = json.dumps(
        {"zoom": 1, "subtitle": {"text_color": "#FFFFFF"}, "ranges": [{"start": 80, "end": 100}]})
    monkeypatch.setitem(sys.modules, "openai", model)
    plan = ed.compile_prompt("줌은 빼고 흰색, 원본 80~100초만", env)
    assert plan["zoom"] == 1
    assert plan["subtitle"] == {"text_color": "#FFFFFF", "position": "bottom"}
    assert plan["ranges"] == [{"start": 80, "end": 100}]
    prompt = model.OpenAI.return_value.chat.completions.create.call_args.kwargs["messages"][0]["content"]
    assert "REFERENCE STYLE DEFAULTS" in prompt
    animated = ed.merge_reference_plan(ref.reference_defaults(env), {"subtitle": {"template": "hype"}})
    assert animated["subtitle"] == {"template": "hype"}


def test_reference_only_no_second_api(tmp_path, monkeypatch):
    env, _ = reference_env(tmp_path, monkeypatch)
    mock = MagicMock()
    monkeypatch.setitem(sys.modules, "openai", mock)
    plan = ed.compile_prompt("", env)
    assert plan["zoom"] == 1.1 and not plan["ranges"]
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    ed.prepare_plan()
    assert ed.current_plan()["subtitle"]["text_color"] == "#FFFF00"
    assert not mock.OpenAI.called


def test_changed_reference_or_model_invalidates_plan(tmp_path, monkeypatch):
    env, path = reference_env(tmp_path, monkeypatch)
    digest = ed.plan_digest("", env)
    assert ed.plan_digest("", dict(env, EDIT_SOURCE_PATH="gameplay/other.mp4")) != digest
    changed = profile()
    changed["suggested_plan"]["zoom"] = 1.2
    assert ed.plan_digest("", dict(env, EDIT_REFERENCE_PROFILE_JSON=json.dumps(changed))) != digest
    with pytest.raises(ValueError):
        ref.reference_profile(dict(env, OPENAI_MODEL="different-model"))
    path.write_bytes(b"new reference")
    with pytest.raises(ValueError):
        ref.reference_profile(env)


def test_reference_cannot_point_to_source(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "gameplay" / "source.mp4"
    path.parent.mkdir()
    path.write_bytes(b"source")
    with pytest.raises(ValueError):
        ref.reference_profile({"EDIT_REFERENCE_PATH": str(path), "AI_PROVIDER": "openai"})


def test_interrupted_media_job_stops_its_encoder_process_group(tmp_path, monkeypatch):
    process = MagicMock()
    process.wait.side_effect = [KeyboardInterrupt(), 0]
    process.poll.return_value = None
    monkeypatch.setattr(media.subprocess, "Popen", lambda *a, **k: process)
    kill = MagicMock()
    monkeypatch.setattr(media.os, "killpg", kill)
    with pytest.raises(KeyboardInterrupt):
        media.run_logged(["ffmpeg"], tmp_path / "job.log", 30)
    if media.os.name == "posix":
        kill.assert_called_once_with(process.pid, media.signal.SIGKILL)
    else:
        process.kill.assert_called_once()


def test_upload_limit_cleans_temporary_files(tmp_path, monkeypatch):
    monkeypatch.setitem(media.MAX_BYTES, "reference", 3)
    upload = io.BytesIO(b"too big")
    upload.name = "../../escape.mp4"
    with pytest.raises(ValueError, match="exceeds"):
        media.import_upload(upload, "reference", tmp_path)
    assert not list((tmp_path / "style_references").iterdir())


@pytest.fixture
def real_video(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg required")
    path = tmp_path / "input.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x240:r=30:d=2",
                    "-f", "lavfi", "-i", "sine=d=2", "-c:v", "libx264", "-threads", "1", "-c:a", "aac", str(path)],
                   check=True, capture_output=True)
    return path


def test_real_uploads_are_separate_and_decodable(real_video, tmp_path):
    upload = io.BytesIO(real_video.read_bytes())
    upload.name = "../../untrusted name.mp4"
    source = media.import_upload(upload, "source", tmp_path)
    reference = media.import_upload(upload, "reference", tmp_path)
    assert source.parent.name == "gameplay"
    assert reference.parent.name == "style_references"
    for path in (source, reference):
        streams = ed.media_info(path)["streams"]
        assert next(s for s in streams if s["codec_type"] == "video")["codec_name"] == "h264"
        assert next(s for s in streams if s["codec_type"] == "audio")["codec_name"] == "aac"
    assert float(ed.media_info(source)["format"]["duration"]) == pytest.approx(2, abs=0.15)


def test_real_reference_observations(real_video, tmp_path):
    work = tmp_path / "frames"
    work.mkdir()
    observations, frames = ref.observe_reference(real_video, work)
    assert observations["has_audio"] and observations["analyzed_seconds"] < 2.2
    assert 3 <= len(frames) <= 36
    assert all(path.exists() and path.stat().st_size for _, path in frames)
    assert frames[0][0] == 0 and frames[-1][0] < observations["analyzed_seconds"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_long_reference_is_trimmed_to_sixty_seconds(tmp_path):
    path = tmp_path / "long.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "color=c=blue:s=160x240:r=15:d=62", "-c:v", "libx264", "-threads", "1", str(path)],
                   check=True, capture_output=True)
    folder = media.media_folder("reference", tmp_path)
    result = media.normalize_media(path, "reference", folder)
    assert float(ed.media_info(result)["format"]["duration"]) == pytest.approx(60, abs=0.15)
    assert json.loads(result.with_suffix(".media.json").read_text())["original_duration"] == pytest.approx(62, abs=0.15)


def test_downloader_is_bounded_and_uses_only_canonical_single_url(tmp_path, monkeypatch):
    calls = []
    def download(cmd, log, timeout):
        calls.append(cmd)
        path = Path(cmd[cmd.index("-o") + 1].replace("%(ext)s", "mp4"))
        path.write_bytes(b"download")
    def normalize(path, role, folder):
        assert path.read_bytes() == b"download"
        return folder / "normalized.mp4"
    monkeypatch.setattr(media, "run_logged", download)
    monkeypatch.setattr(media, "youtube_runtime_args", lambda: ["--js-runtimes", "deno:/test/deno"])
    monkeypatch.setattr(media, "normalize_media", normalize)
    media.import_youtube("https://youtu.be/abcdefghijk?list=not-used", "reference", tmp_path)
    cmd = calls[0]
    assert "--no-playlist" in cmd and "--max-filesize" in cmd
    assert cmd[-1] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert "list=" not in cmd[-1]
    assert "--match-filters" in cmd
    assert cmd[cmd.index("-f") + 1] == "bv[height<=720]+ba/b[height<=720]"
    assert cmd[cmd.index("--merge-output-format") + 1] == "mkv"
    assert cmd[cmd.index("--js-runtimes") + 1] == "deno:/test/deno"


def test_runtime_found_in_home_even_when_path_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(media.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("YTDLP_JS_RUNTIME", raising=False)
    monkeypatch.setattr(media.shutil, "which", lambda _: None)
    executable = tmp_path / ".deno/bin/deno"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\necho 'deno 2.3.1 (stable)'\n")
    executable.chmod(0o755)
    assert media.youtube_runtime_args() == ["--js-runtimes", f"deno:{executable}"]


@pytest.mark.parametrize("version,accepted", [("v18.20.0", False), ("v22.0.0", True), ("v24.1.0", True)])
def test_node_version_checked(tmp_path, monkeypatch, version, accepted):
    executable = tmp_path / "node"
    executable.write_text(f"#!/bin/sh\necho '{version}'\n")
    executable.chmod(0o755)
    monkeypatch.setenv("YTDLP_JS_RUNTIME", f"node:{executable}")
    if accepted:
        assert media.youtube_runtime_args() == ["--js-runtimes", f"node:{executable}"]
    else:
        with pytest.raises(RuntimeError, match="Deno"):
            media.youtube_runtime_args()


def test_missing_runtime_has_actionable_error_and_no_download(tmp_path, monkeypatch):
    monkeypatch.setenv("YTDLP_JS_RUNTIME", "deno:/missing/deno")
    downloader = MagicMock()
    monkeypatch.setattr(media, "run_logged", downloader)
    with pytest.raises(RuntimeError, match="yt-dlp\\[default\\]"):
        media.import_youtube("https://youtu.be/abcdefghijk", "reference", tmp_path)
    assert not downloader.called


def test_vision_payload_and_sampling_limit(tmp_path, monkeypatch):
    env, path = reference_env(tmp_path, monkeypatch)
    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"reference jpeg bytes")
    monkeypatch.setattr(ref, "observe_reference", lambda *a: ({"analyzed_seconds": 2}, [(0, frame)]))
    model = MagicMock()
    response = profile()
    response["effects"] = [{"type": "zoom", "description": "고정 확대"}]
    model.OpenAI.return_value.chat.completions.create.return_value.choices[0].message.content = json.dumps(response)
    monkeypatch.setitem(sys.modules, "openai", model)
    result = ref.analyze_reference(path, env)
    request = model.OpenAI.return_value.chat.completions.create.call_args.kwargs
    content = request["messages"][0]["content"]
    assert request["model"] == "vision-model"
    assert content[-1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "NOT audio" in content[0]["text"]
    assert any("정지 프레임" in x for x in result["profile"]["limitations"])
    assert path.with_suffix(".style.json").exists()
    assert "고정 확대" in result["profile"]["effects"]
    assert json.loads(path.with_suffix(".style-response.json").read_text())["effects"] == response["effects"]


@pytest.mark.parametrize("success", [True, False])
def test_gemini_cleanup_on_success_and_failure(tmp_path, monkeypatch, success):
    env, path = reference_env(tmp_path, monkeypatch)
    env.update(AI_PROVIDER="gemini", GEMINI_MODEL="gemini-model")
    monkeypatch.setattr(ref, "observe_reference", lambda *a: ({"analyzed_seconds": 2}, []))
    api = MagicMock()
    client = api.Client.return_value
    client.files.upload.return_value = SimpleNamespace(name="remote-file", state=SimpleNamespace(name="ACTIVE"))
    client.models.generate_content.return_value.text = json.dumps(profile())
    if not success:
        client.models.generate_content.side_effect = RuntimeError("API failed")
    monkeypatch.setitem(sys.modules, "google", SimpleNamespace(genai=api))
    if success:
        ref.analyze_reference(path, env)
    else:
        with pytest.raises(RuntimeError):
            ref.analyze_reference(path, env)
    client.files.delete.assert_called_once_with(name="remote-file")


def test_job_uses_only_selected_source(tmp_path, monkeypatch):
    from dashboard.utils.process import ProcessManager
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "gameplay" / "source.mp4"
    source.parent.mkdir()
    source.write_bytes(b"source")
    process = MagicMock()
    monkeypatch.setattr("dashboard.utils.process.subprocess.Popen", process)
    ProcessManager().start({"EDIT_SOURCE_PATH": str(source)})
    assert process.call_args.args[0][-2:] == ["--input", str(source)]


def test_reference_ui_flow(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from dashboard.utils import config
    import dashboard.components.reference_inputs as ui
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    def importer(url, role):
        path = media.media_folder(role, tmp_path) / f"{role}.mp4"
        path.write_bytes(role.encode())
        return path
    def analyzer(path, env):
        return {"profile": ref.validate_profile(profile()), "key": ref.profile_key(path, env)}
    monkeypatch.setattr(ui, "import_youtube", importer)
    monkeypatch.setattr(ui, "analyze_reference", analyzer)
    page = Path(__file__).resolve().parents[1] / "src/dashboard/pages/1_Generate.py"
    at = AppTest.from_file(str(page), default_timeout=30).run()
    assert not at.exception
    for role in ("source", "reference"):
        at.radio(key=f"{role}_input_method").set_value("YouTube 링크").run()
        at.text_input(key=f"{role}_url").set_value("https://youtu.be/abcdefghijk").run()
        at.button(key=f"import_{role}").click().run()
        assert not at.exception
    at.button(key="analyze_reference_style").click().run()
    assert not at.exception
    assert "EDIT_REFERENCE_PROFILE_JSON" in config.load_env_values()[1]
    at.text_area(key="edit_prompt_text").set_value("한국어 반응 자막, 줌 줄이기").run()
    assert not at.exception
    assert config.load_env_values()[1]["EDIT_PROMPT"] == "한국어 반응 자막, 줌 줄이기"
    assert not any(button.key == "analyze_edit_prompt" for button in at.button)
    at.button(key="clear_reference").click().run()
    assert not at.exception
    assert config.load_env_values()[1]["EDIT_REFERENCE_PATH"] == ""
    assert "EDIT_PLAN_JSON" not in config.load_env_values()[1]
