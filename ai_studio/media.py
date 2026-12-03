"""Read-only media ingestion and managed FFmpeg subprocesses."""

from __future__ import annotations

import json
import logging
import math
import os
import queue
import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path
from threading import Event, Thread
from typing import Callable

from .project import Asset, Cancelled, StudioError

LOG = logging.getLogger(__name__)
Progress = Callable[[float, str], None]
IMAGES = frozenset(".jpg .jpeg .png .webp .bmp .tif .tiff .avif .heic".split())
VIDEOS = frozenset(".mp4 .mov .m4v .mkv .avi .webm .mts .m2ts .mpg .mpeg .wmv .3gp .dv".split())
AUDIO = frozenset(".mp3 .wav .flac .aac .m4a .opus .ogg .aiff .aif .wma".split())
MEDIA_EXTENSIONS = IMAGES | VIDEOS | AUDIO


def check_cancel(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled("Operation cancelled.")


def quiet_progress(fraction: float, message: str) -> None:
    pass


def number(value: float) -> str:
    return f"{value:.9f}".rstrip("0").rstrip(".") or "0"


def _positive(value, default: float = 0) -> float:
    try:
        result = float(value)
        return result if result > 0 and math.isfinite(result) else default
    except (ValueError, TypeError, OverflowError):
        return default


class MediaTools:
    def __init__(self) -> None:
        self.ffmpeg = shutil.which(os.environ.get("AI_STUDIO_FFMPEG", "ffmpeg"))
        self.ffprobe = shutil.which(os.environ.get("AI_STUDIO_FFPROBE", "ffprobe"))
        if not self.ffmpeg or not self.ffprobe:
            raise StudioError("FFmpeg and FFprobe are required on PATH. On Windows, run Setup-Windows.cmd.")
        self.flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self._nvenc: bool | None = None

    def command(self, *args: str) -> list[str]:
        return [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", *args]

    @staticmethod
    def input(path: str, *options: str) -> list[str]:
        return ["-protocol_whitelist", "file", *options, "-i", path]

    def capture(
        self, command: list[str], *, timeout: int = 60, cancel: Event | None = None
    ) -> bytes:
        check_cancel(cancel)
        try:
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  stdin=subprocess.DEVNULL, creationflags=self.flags) as process:
                elapsed = 0.0
                try:
                    while True:
                        check_cancel(cancel)
                        try:
                            out, err = process.communicate(timeout=0.15)
                            break
                        except subprocess.TimeoutExpired:
                            elapsed += 0.15
                            if elapsed >= timeout:
                                raise StudioError(f"Media command timed out after {timeout} seconds.")
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate()
                if process.returncode:
                    raise StudioError(self._error(err))
                return out
        except OSError as exc:
            raise StudioError(f"Could not start the media tools: {exc}") from exc

    @staticmethod
    def _error(stderr: bytes) -> str:
        detail = stderr.decode("utf-8", errors="replace").strip()
        LOG.debug("FFmpeg diagnostic: %s", detail)
        lines = detail.splitlines()
        excerpt = lines if len(lines) <= 10 else [*lines[:5], *lines[-5:]]
        return "\n".join(excerpt)[:2600] or "The media command failed."

    def render_command(self, args: list[str], cwd: Path, duration: float, progress: Progress,
                       label: str, cancel: Event | None) -> None:
        check_cancel(cancel)
        command = self.command("-y", "-filter_threads", "2", "-filter_complex_threads", "2",
                               "-progress", "pipe:1", "-nostats", *args)
        with tempfile.TemporaryFile() as stderr:
            try:
                with subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=stderr,
                                      stdin=subprocess.DEVNULL, creationflags=self.flags) as process:
                    updates: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()

                    def read_updates() -> None:
                        assert process.stdout is not None
                        for line in process.stdout:
                            updates.put(line)
                        updates.put(None)

                    reader = Thread(target=read_updates, daemon=True)
                    reader.start()
                    try:
                        while True:
                            check_cancel(cancel)
                            try:
                                update = updates.get(timeout=0.15)
                            except queue.Empty:
                                continue
                            if update is None:
                                break
                            if update.startswith(b"out_time_us="):
                                stamp = update.split(b"=", 1)[1].strip()
                                if stamp.lstrip(b"-").isdigit():
                                    progress(max(0, min(0.99, int(stamp) / 1e6 / duration)), label)
                        while process.poll() is None:
                            check_cancel(cancel)
                            try:
                                process.wait(timeout=0.15)
                            except subprocess.TimeoutExpired:
                                continue
                        if process.returncode:
                            stderr.seek(0, os.SEEK_END)
                            stderr.seek(max(0, stderr.tell() - 12000))
                            raise StudioError(f"{label} failed.\n{self._error(stderr.read())}")
                    finally:
                        if process.poll() is None:
                            process.kill()
                            process.wait()
                        reader.join()
            except OSError as exc:
                raise StudioError(f"{label} could not start: {exc}") from exc

    def probe(self, path: Path, cancel: Event | None = None) -> Asset:
        try:
            filename = path.resolve(strict=True)
        except OSError as exc:
            raise StudioError(f"File is unavailable: {path.name}") from exc
        suffix = filename.suffix.lower()
        if not filename.is_file() or suffix not in MEDIA_EXTENSIONS:
            raise StudioError(f"Unsupported media type: {path.name}")
        command = [self.ffprobe, "-v", "error", "-protocol_whitelist", "file",
                   "-show_streams", "-show_format", "-of", "json", str(filename)]
        try:
            metadata = json.loads(self.capture(command, timeout=20, cancel=cancel))
        except (json.JSONDecodeError, StudioError) as exc:
            if isinstance(exc, Cancelled):
                raise
            raise StudioError(f"Cannot read {filename.name}: {exc}") from exc
        streams = metadata.get("streams", [])
        container = metadata.get("format", {})
        video = next((s for s in streams if s.get("codec_type") == "video"
                      and not s.get("disposition", {}).get("attached_pic")), None)
        audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        audio_index = audio["index"] if audio else -1
        if video and suffix not in AUDIO:
            width, height = video.get("width", 0), video.get("height", 0)
            sar = video.get("sample_aspect_ratio", "1:1").replace(":", "/")
            try:
                width = round(width * float(Fraction(sar)))
            except (ValueError, ZeroDivisionError):
                pass
            rotation = next((s.get("rotation", 0) for s in video.get("side_data_list", [])
                             if "rotation" in s), 0)
            if abs(rotation) % 180 == 90:
                width, height = height, width
            try:
                fps = float(Fraction(video.get("avg_frame_rate", "0/1")))
            except (ValueError, ZeroDivisionError):
                fps = 0
            if width <= 0 or height <= 0:
                raise StudioError(f"No decodable picture in {filename.name}.")
            kind = "image" if suffix in IMAGES else "video"
            duration = _positive(video.get("duration"), _positive(container.get("duration")))
            if kind == "video" and duration < 0.12:
                raise StudioError(f"Video is too short or has no readable duration: {filename.name}.")
            hdr = video.get("color_transfer") in ("smpte2084", "arib-std-b67")
            return Asset(str(filename), kind, duration if kind == "video" else 0,
                         width, height, fps, video["index"], audio_index, hdr)
        if audio:
            return Asset(str(filename), "audio", _positive(audio.get("duration"),
                         _positive(container.get("duration"))), audio_index=audio_index)
        raise StudioError(f"No usable media stream in {filename.name}.")

    def thumbnail(self, asset: Asset, cancel: Event | None = None) -> bytes:
        offset = min(asset.duration * 0.15, 2.0)
        args = self.input(asset.path, "-threads", "2", "-ss", number(offset))
        return self.capture(self.command(*args, "-map", f"0:{asset.video_index}", "-an",
                            "-vf", "scale=192:108:force_original_aspect_ratio=decrease,setsar=1",
                            "-frames:v", "1", "-threads", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"),
                            timeout=15, cancel=cancel)

    def require_export_build(self) -> None:
        encoders = self.capture(self.command("-encoders"), timeout=15).decode(errors="replace")
        filters = self.capture(self.command("-filters"), timeout=15).decode(errors="replace")

        def names(listing: str) -> set[str]:
            entries = (line.split() for line in listing.splitlines())
            return {parts[1] for parts in entries if len(parts) > 2}

        missing = ({"libx264", "aac", "mov_text"} - names(encoders)) | (
            {"crop", "deshake", "drawtext", "loudnorm", "lut3d", "scale",
             "sidechaincompress", "xfade", "zoompan"} - names(filters)
        )
        if missing:
            raise StudioError("Install a full FFmpeg build. Missing: " + ", ".join(sorted(missing)))

    def nvenc_available(self, cancel: Event | None = None) -> bool:
        if self._nvenc is None:
            try:
                self.capture(self.command("-f", "lavfi", "-i", "color=size=128x128:r=24",
                                          "-frames:v", "2", "-c:v", "h264_nvenc", "-f", "null", "-"),
                             timeout=10, cancel=cancel)
                self._nvenc = True
            except Cancelled:
                raise
            except StudioError:
                self._nvenc = False
        return self._nvenc
