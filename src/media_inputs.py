"""Bounded file/YouTube imports for source footage and separate style references."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import signal
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs, urlparse

from edit_director import media_info

VIDEO_SUFFIXES = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"}
MAX_BYTES = {"source": 512 * 1024**2, "reference": 200 * 1024**2}
REFERENCE_SECONDS = 60


def content_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def media_folder(role: str, root: Path) -> Path:
    if role not in MAX_BYTES:
        raise ValueError("Unknown media role")
    folder = root / ("gameplay" if role == "source" else "style_references")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def owned_media_path(value: str, role: str, root: Path | None = None) -> Path:
    root = Path.cwd() if root is None else root
    path = Path(value).resolve()
    folder = media_folder(role, root).resolve()
    if path.parent != folder or not path.is_file() or path.suffix.lower() not in VIDEO_SUFFIXES:
        raise ValueError(f"Selected {role} file is missing or outside its media folder")
    return path


def youtube_url(value: str) -> str:
    """Normalize only individual YouTube videos; reject playlists, arbitrary hosts and local URLs."""
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
        raise ValueError("Use a YouTube video URL or upload a video file")
    host = (parsed.hostname or "").lower()
    parts = parsed.path.strip("/").split("/")
    if host in {"youtu.be", "www.youtu.be"}:
        identifier = parts[0]
    elif host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if parsed.path == "/watch":
            identifier = parse_qs(parsed.query).get("v", [""])[0]
        elif len(parts) == 2 and parts[0] in {"shorts", "live", "embed"}:
            identifier = parts[1]
        else:
            identifier = ""
    else:
        raise ValueError("Links currently support YouTube only; use file upload for other sites")
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", identifier):
        raise ValueError("A single YouTube video URL is required")
    return f"https://www.youtube.com/watch?v={identifier}"


def run_logged(command: list[str], log_path: Path, timeout: int) -> None:
    """Keep output off RAM and terminate child encoders too on POSIX timeouts."""
    with log_path.open("w") as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=os.name == "posix")
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.wait()
            raise RuntimeError("Media import timed out; try a shorter video") from None
        except BaseException:
            if process.poll() is None:
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
                process.wait()
            raise
    if code:
        with log_path.open("rb") as log:
            log.seek(max(0, log_path.stat().st_size - 1800))
            detail = log.read().decode("utf-8", errors="replace")
        raise RuntimeError("Media processing failed: " + detail)


def normalize_media(incoming: Path, role: str, folder: Path) -> Path:
    info = media_info(incoming)
    if not any(s.get("codec_type") == "video" for s in info["streams"]):
        raise ValueError("The input has no video stream")
    duration = float(info["format"]["duration"])
    if duration <= 0 or (role == "source" and duration > 7200):
        raise ValueError("Source videos must be positive and at most two hours")
    digest = content_hash(incoming)
    output = folder / f"{role}_{digest[:20]}.mp4"
    if output.exists():
        media_info(output)
        return output
    with tempfile.TemporaryDirectory(prefix=".import-", dir=folder) as working:
        temporary = Path(working) / "normalized.mp4"
        log_path = folder / f"{role}_{digest[:20]}.import.log"
        cmd = ["ffmpeg", "-y", "-nostdin", "-threads", "1", "-i", str(incoming)]
        if role == "reference":
            cmd += ["-t", str(REFERENCE_SECONDS)]
        width, fps = (480, 15) if role == "reference" else (720, 30)
        cmd += ["-map", "0:v:0", "-map", "0:a:0?", "-filter_threads", "1",
                "-vf", f"scale=w='trunc(min({width},iw)/2)*2':h=-2,fps={fps},setsar=1",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", "1",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart", str(temporary)]
        run_logged(cmd, log_path, 900 if role == "reference" else 3600)
        media_info(temporary)
        temporary.replace(output)
    output.with_suffix(".media.json").write_text(json.dumps({
        "role": role, "original_duration": duration,
        "analyzed_limit": REFERENCE_SECONDS if role == "reference" else None,
        "original_sha256": digest,
    }), encoding="utf-8")
    return output


def import_upload(upload, role: str, root: Path | None = None) -> Path:
    root = Path.cwd() if root is None else root
    folder = media_folder(role, root)
    suffix = Path(upload.name).suffix.lower()
    if suffix not in VIDEO_SUFFIXES:
        raise ValueError("Unsupported video file type")
    with tempfile.TemporaryDirectory(prefix=".upload-", dir=folder) as working:
        incoming = Path(working) / ("incoming" + suffix)
        upload.seek(0)
        size = 0
        with incoming.open("wb") as stream:
            while chunk := upload.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_BYTES[role]:
                    raise ValueError(f"Upload exceeds {MAX_BYTES[role] // 1024**2} MiB")
                stream.write(chunk)
        if not size:
            raise ValueError("Uploaded file is empty")
        return normalize_media(incoming, role, folder)


def import_youtube(value: str, role: str, root: Path | None = None) -> Path:
    root = Path.cwd() if root is None else root
    folder = media_folder(role, root)
    url = youtube_url(value)
    runtime_args = youtube_runtime_args()
    key = hashlib.sha256(url.encode()).hexdigest()[:20]
    with tempfile.TemporaryDirectory(prefix=".download-", dir=folder) as working:
        work = Path(working)
        cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-progress",
               "--socket-timeout", "15", "--retries", "2", "--fragment-retries", "2",
               "--concurrent-fragments", "1", "--match-filters", "!is_live",
               "--max-filesize", str(MAX_BYTES[role]),
               "-f", "bv[height<=720]+ba/b[height<=720]",
               "--merge-output-format", "mkv",
               *runtime_args,
               "-o", str(work / "incoming.%(ext)s"), "--", url]
        run_logged(cmd, folder / f"{role}_{key}.download.log", 1800)
        candidates = [p for p in work.iterdir() if p.suffix.lower() in VIDEO_SUFFIXES]
        if len(candidates) != 1 or candidates[0].stat().st_size > MAX_BYTES[role]:
            raise ValueError("No single video was downloaded within the size limit")
        return normalize_media(candidates[0], role, folder)


def youtube_runtime_args() -> list[str]:
    """Find a supported runtime even if a service did not inherit the interactive shell PATH."""
    configured = os.getenv("YTDLP_JS_RUNTIME", "").strip()
    candidates = []
    if configured:
        name, separator, path = configured.partition(":")
        if name not in {"deno", "node"}:
            raise ValueError("YTDLP_JS_RUNTIME must be deno[:path] or node[:path]")
        candidates.append((name, path if separator else shutil.which(name)))
    else:
        candidates = [
            ("deno", shutil.which("deno")),
            ("deno", str(Path.home() / ".deno" / "bin" / "deno")),
            ("node", shutil.which("node")),
        ]
    for name, executable in candidates:
        if not executable or not os.path.isfile(executable) or not os.access(executable, os.X_OK):
            continue
        try:
            result = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=5)
            version = re.search(r"(?:deno\s+|v)(\d+)\.(\d+)\.(\d+)", result.stdout)
            minimum = (2, 3, 0) if name == "deno" else (22, 0, 0)
            if result.returncode == 0 and version and tuple(map(int, version.groups())) >= minimum:
                return ["--js-runtimes", f"{name}:{executable}"]
        except (OSError, subprocess.TimeoutExpired):
            continue
    raise RuntimeError(
        "YouTube 다운로드에 Deno 2.3 이상 또는 Node.js 22 이상이 필요합니다. "
        "Deno 설치 후 .venv/bin/python -m pip install -U 'yt-dlp[default]'를 실행하세요. "
        "설치 위치가 다르면 YTDLP_JS_RUNTIME=deno:/절대경로/deno를 설정하세요."
    )
