"""Memory-bounded timeline assembly and atomic MP4 publication."""

from __future__ import annotations

import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from .effects import AUDIO_RATE, prepare_effects, shot_filters
from .media import MediaTools, Progress, check_cancel, number, quiet_progress
from .models import model_directory, transcribe
from .project import Cancelled, PlacedClip, Project, StudioError, ensure_separate

LOG = logging.getLogger(__name__)
CPU_QUALITY = {"Standard": "23", "High": "18", "Master": "15"}
GPU_QUALITY = {"Standard": "24", "High": "19", "Master": "16"}


@dataclass(frozen=True)
class Piece:
    first: PlacedClip
    begin: int
    end: int
    second: PlacedClip | None = None

    @property
    def frames(self) -> int:
        return self.end - self.begin


@dataclass(frozen=True)
class RenderResult:
    path: Path
    duration: float
    encoder: str
    subtitles: bool


def pieces(placed: list[PlacedClip]) -> list[Piece]:
    output = []
    for i, shot in enumerate(placed):
        following = placed[i + 1] if i + 1 < len(placed) else None
        outgoing = following.incoming if following else 0
        output.append(Piece(shot, shot.incoming, shot.frames - outgoing))
        if following and outgoing:
            output.append(Piece(shot, shot.frames - outgoing, shot.frames, following))
    return output


def _encoder(name: str, project: Project) -> list[str]:
    quality = project.export.quality
    if name == "h264_nvenc":
        settings = ["-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", GPU_QUALITY[quality], "-b:v", "0"]
    else:
        settings = ["-preset", "fast", "-crf", CPU_QUALITY[quality], "-threads", "4"]
    return ["-c:v", name, *settings, "-pix_fmt", "yuv420p", "-profile:v", "high",
            "-bf", "0", "-g", str(project.export.fps * 2)]


def _render_pieces(project: Project, tools: MediaTools, timeline: list[Piece], work: Path, encoder: str,
                   size: tuple[int, int], title_font: bool, progress: Progress,
                   cancel: Event | None) -> None:
    fps = project.export.fps
    total = sum(piece.frames for piece in timeline)
    position = 0
    manifest = []
    for i, piece in enumerate(timeline):
        check_cancel(cancel)
        graph: list[str] = []
        duration = piece.frames / fps
        first_shot = piece.first
        args, video, audio, next_input = shot_filters(project, first_shot, 0, piece.begin, piece.end,
                                          *size, title_font, bool(project.title and i == 0), graph)
        if piece.second:
            second_args, second_video, second_audio, _ = shot_filters(
                project, piece.second, next_input, 0, piece.frames, *size, title_font, False, graph,
            )
            args += second_args
            transition = piece.second.clip.transition
            # Match exactly the timeline's overlap in frames before delivery.
            graph.append(f"[{video}][{second_video}]xfade=transition={transition}:duration={number(duration)}:"
                         f"offset=0,trim=end_frame={piece.frames}[blend]")
            graph.extend((
                f"[{audio}]afade=t=out:d={number(duration)}:curve=qsin[fadeout]",
                f"[{second_audio}]afade=t=in:d={number(duration)}:curve=qsin[fadein]",
                "[fadeout][fadein]amix=inputs=2:duration=first:normalize=0[cross]",
            ))
            video, audio = "blend", "cross"
        name = f"piece-{i:04d}.mov"
        command = [*args, "-filter_complex", ";".join(graph), "-map", f"[{video}]", "-map", f"[{audio}]",
                   *_encoder(encoder, project), "-c:a", "pcm_s16le", "-ar", str(AUDIO_RATE),
                   "-video_track_timescale", str(fps * 1000), name]
        progress(.03 + .80 * position / total, f"Rendering section {i + 1} of {len(timeline)}")

        def report(fraction: float, label: str) -> None:
            progress(.03 + .80 * (position + fraction * piece.frames) / total, label)

        tools.render_command(command, work, duration, report,
                             f"Section {i + 1} of {len(timeline)}", cancel)
        manifest.append(f"file '{name}'\nduration {number(duration)}\n")
        position += piece.frames
    (work / "pieces.ffconcat").write_text("ffconcat version 1.0\n" + "".join(manifest), encoding="ascii")


def _assembly(project: Project, tools: MediaTools, work: Path, duration: float, preview: bool,
              has_source_audio: bool, progress: Progress, cancel: Event | None) -> bool:
    inputs = tools.input("pieces.ffconcat", "-f", "concat", "-safe", "1")
    track = tools.probe(Path(project.music), cancel) if project.music else None
    if track and track.audio_index < 0:
        raise StudioError("The selected music file has no editable audio.")
    if track:
        inputs += tools.input(track.path, "-stream_loop", "-1")
    subtitles = False
    if project.subtitle_model and has_source_audio and not preview:
        progress(.84, "Preparing source speech")
        tools.render_command([*tools.input("pieces.ffconcat", "-f", "concat", "-safe", "1"),
                              "-map", "0:a:0", "-vn", "-ar", "16000", "-ac", "1", "speech.wav"],
                             work, duration, quiet_progress, "Preparing subtitles", cancel)
        progress(.86, "Transcribing source speech locally")
        subtitles = transcribe(project.subtitle_model, work / "speech.wav", work / "captions.srt", cancel)
    if subtitles:
        inputs += tools.input("captions.srt")

    end = number(duration)
    graph = [f"[0:a:0]aresample={AUDIO_RATE},volume={number(project.source_volume)},"
             f"apad,atrim=duration={end},asetpts=N/SR/TB[source]"]
    mixed = "source"
    if track:
        fade = min(.8, duration / 3)
        graph.append(f"[1:{track.audio_index}]aresample={AUDIO_RATE},"
                     f"aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=N/SR/TB,"
                     f"volume={number(project.music_volume)},atrim=duration={end},"
                     f"afade=t=in:d={number(fade / 2)},afade=t=out:st={number(duration - fade)}:"
                     f"d={number(fade)}[music]")
        if project.duck_music and project.source_volume:
            graph += ["[source]asplit=2[voice][key]",
                      "[music][key]sidechaincompress=threshold=.035:ratio=7:attack=18:release=290:makeup=1[duck]",
                      "[voice][duck]amix=inputs=2:duration=first:normalize=0[sum]"]
        else:
            graph.append("[source][music]amix=inputs=2:duration=first:normalize=0[sum]")
        mixed = "sum"
    has_audible_track = (has_source_audio and project.source_volume > 0) or (
        track is not None and project.music_volume > 0
    )
    normalize = project.normalize and has_audible_track and duration >= 3

    def master(use_normalization: bool) -> None:
        gain = "loudnorm=I=-16:TP=-1.5:LRA=11" if use_normalization else "alimiter=limit=.85:level=false:latency=true"
        final = f"[{mixed}]{gain},aresample={AUDIO_RATE},apad,atrim=duration={end},asetpts=N/SR/TB[master]"
        command = [*inputs, "-filter_complex", ";".join([*graph, final]), "-map", "0:v:0", "-map", "[master]"]
        if subtitles:
            command += ["-map", "2:0" if track else "1:0", "-c:s", "mov_text", "-metadata:s:s:0",
                        "title=Auto-generated subtitles", "-disposition:s:0", "default"]
        command += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", end,
                    "-movflags", "+faststart", "finished.mp4"]
        tools.render_command(command, work, duration,
                             lambda fraction, message: progress(.91 + fraction * .08, message),
                             "Finalizing MP4", cancel)

    progress(.91, "Mixing audio and finalizing MP4")
    try:
        master(normalize)
    except Cancelled:
        raise
    except StudioError as exc:
        if not normalize or "NaN" not in str(exc):
            raise
        LOG.info("Loudness measurement was undefined. Applying peak limiting instead.")
        master(False)
    return subtitles


def _publish(temp: Path, destination: Path) -> None:
    try:
        # Claim the user-selected path exclusively. A competing render cannot replace it.
        with destination.open("xb"):
            pass
    except FileExistsError as exc:
        raise StudioError("An export already exists at that path.") from exc
    try:
        os.replace(temp, destination)
    except OSError:
        destination.unlink(missing_ok=True)
        raise


def render(project: Project, output: Path, tools: MediaTools, *, preview: bool = False,
           progress: Progress = quiet_progress, cancel: Event | None = None) -> RenderResult:
    placed = project.placements()
    if not placed:
        raise StudioError("Generate a timeline before rendering.")
    if output.suffix.lower() != ".mp4":
        raise StudioError("Choose an .mp4 export filename.")
    ensure_separate(output, [asset.path for asset in project.assets] + [project.music, project.lut])
    if output.exists() or output.is_symlink():
        raise StudioError("An export already exists at that path. Choose a new filename.")
    output = output.resolve()
    for shot in placed:
        if not Path(shot.asset.path).is_file():
            raise StudioError(f"Source media is missing: {shot.asset.name}")
    if project.subtitle_model and not preview:
        model_directory(project.subtitle_model, "Automatic subtitles")
    width, height = project.export.dimensions()
    if preview:
        scale = min(1, 480 / min(width, height))
        width, height = round(width * scale / 2) * 2, round(height * scale / 2) * 2
    size = width, height
    timeline = pieces(placed)
    duration = sum(piece.frames for piece in timeline) / project.export.fps
    codec = "libx264"
    if not preview and project.export.encoder != "CPU":
        progress(.01, "Checking NVIDIA encoding")
        if tools.nvenc_available(cancel):
            codec = "h264_nvenc"
        elif project.export.encoder == "NVIDIA":
            progress(.02, "NVIDIA encoding unavailable · using CPU")
    try:
        with tempfile.TemporaryDirectory(prefix=".studio-render-", dir=output.parent) as temp:
            work = Path(temp)
            title_font = prepare_effects(project, work)
            try:
                _render_pieces(project, tools, timeline, work, codec, size, title_font, progress, cancel)
            except Cancelled:
                raise
            except StudioError as exc:
                if codec != "h264_nvenc":
                    raise
                LOG.info("Retrying the export using software encoding: %s", exc)
                codec = "libx264"
                progress(.02, "NVIDIA encoding failed · retrying on CPU")
                _render_pieces(project, tools, timeline, work, codec, size, title_font, progress, cancel)
            has_source_audio = any(shot.asset.audio_index >= 0 for shot in placed)
            subtitles = _assembly(project, tools, work, duration, preview, has_source_audio, progress, cancel)
            check_cancel(cancel)
            _publish(work / "finished.mp4", output)
    except OSError as exc:
        raise StudioError(f"Could not write the export: {exc}") from exc
    progress(1.0, f"Saved {output.name}")
    return RenderResult(output, duration, codec, subtitles)
