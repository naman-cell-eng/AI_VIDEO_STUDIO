"""Music onset analysis and looping beat positions."""

from __future__ import annotations

import wave
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

import numpy as np

from .media import MediaTools, Progress, check_cancel, number
from .project import Asset, StudioError

if TYPE_CHECKING:
    from .timeline import TimelineCut

RATE = 16000
SOUNDTRACK_RATE = 48000
WINDOW = 512
HOP = 160


@dataclass(frozen=True)
class Beats:
    positions: tuple[float, ...]
    period: float | None = None


def detect_onsets(samples: np.ndarray) -> Beats:
    if samples.size < RATE // 2 or np.max(np.abs(samples)) < 0.0005:
        return Beats(())
    window = np.hanning(WINDOW).astype(np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(samples, WINDOW)[::HOP]
    # Compute positive log spectral flux in bounded batches.
    chunks = []
    previous = np.zeros(WINDOW // 2 + 1)
    for start in range(0, len(frames), 1000):
        spectrum = np.log1p(np.abs(np.fft.rfft(frames[start:start + 1000] * window, axis=1)) * 6)
        change = np.diff(spectrum, axis=0, prepend=previous[None, :])
        chunks.append(np.maximum(change, 0).mean(axis=1))
        previous = spectrum[-1]
    flux = np.concatenate(chunks)
    floor = np.convolve(flux, np.ones(51) / 51, mode="same")
    minimum = max(0.006, float(np.percentile(flux, 75)) * 0.65)
    peaks = np.flatnonzero((flux[1:-1] >= flux[:-2]) & (flux[1:-1] > flux[2:])
                           & (flux[1:-1] > floor[1:-1] * 1.6 + minimum)) + 1
    kept: list[int] = []
    for index in peaks:
        if not kept or index - kept[-1] >= 20:
            kept.append(int(index))
        elif flux[index] > flux[kept[-1]]:
            kept[-1] = int(index)
    times = tuple(round((index * HOP + WINDOW / 2) / RATE, 3) for index in kept)
    periods = [next_ - first for first, next_ in zip(times, times[1:]) if 0.28 <= next_ - first <= 1.2]
    period = round(float(np.median(periods)), 3) if len(periods) >= 3 else None
    return Beats(times, period)


def analyze_music(tools: MediaTools, track: Asset, seconds: float, cancel: Event | None = None) -> Beats:
    if track.audio_index < 0:
        return Beats(())
    data = tools.capture(
        tools.command(*tools.input(track.path, "-threads", "2"), "-map", f"0:{track.audio_index}",
                      "-t", number(seconds + 1), "-vn", "-ac", "1", "-ar", str(RATE),
                      "-f", "f32le", "pipe:1"),
        timeout=120, cancel=cancel,
    )
    samples = np.frombuffer(data, dtype="<f4")
    beats = detect_onsets(samples)
    length = samples.size / RATE
    if not beats.positions or length >= seconds or length < 0.5:
        return beats
    positions = []
    for loop in range(int(seconds / length) + 1):
        positions.extend(time + loop * length for time in beats.positions if time + loop * length < seconds)
    return Beats(tuple(positions), beats.period)


def write_camera_audio(cuts: list[TimelineCut], fps: int, output: Path, tools: MediaTools, *,
                       sample_rate: int, channels: int, cancel: Event | None = None) -> bool:
    """Assemble source audio on the cut grid, with silence for unavailable samples."""
    has_source = False
    with wave.open(str(output), "wb") as handle:
        handle.setparams((channels, 2, sample_rate, 0, "NONE", "not compressed"))
        for cut in cuts:
            check_cancel(cancel)
            start = round(Fraction(cut.offset * sample_rate, fps))
            stop = round(Fraction((cut.offset + cut.frames) * sample_rate, fps))
            size = (stop - start) * channels * 2
            sound = b""
            if cut.asset.audio_index >= 0 and cut.asset.kind == "video":
                has_source = True
                seek = number(float(cut.source_start - cut.source_origin))
                duration = number((stop - start) / sample_rate)
                sound = tools.capture(tools.command(
                    *tools.input(cut.asset.path, "-threads", "2", "-ss", seek),
                    "-map", f"0:{cut.asset.audio_index}", "-t", duration, "-ac", str(channels),
                    "-af", f"aresample={sample_rate}:async=1:first_pts=0", "-f", "s16le", "pipe:1",
                ), timeout=90, cancel=cancel)
            handle.writeframesraw(sound[:size].ljust(size, b"\0"))
    return has_source


def render_soundtrack(tools: MediaTools, path: Path, output: Path, duration: float, gain: float,
                      progress: Progress, label: str, cancel: Event | None) -> None:
    music = tools.probe(path, cancel)
    if music.audio_index < 0 or music.duration <= 0:
        raise StudioError("The soundtrack needs a readable audio stream with a known duration.")
    fade = min(.5, duration / 4)
    args = [
        *tools.input(music.path, "-stream_loop", "-1", "-threads", "2"),
        "-map", f"0:{music.audio_index}", "-vn", "-t", number(duration), "-ac", "2", "-ar", str(SOUNDTRACK_RATE),
        "-af", f"volume={number(gain)},alimiter=limit=.95:level=false:latency=true,"
               f"afade=t=in:d={number(fade / 4)},"
               f"afade=t=out:st={number(duration - fade)}:d={number(fade)}",
        "-c:a", "pcm_s16le", str(output),
    ]
    tools.render_command(args, output.parent, duration, progress, label, cancel)
