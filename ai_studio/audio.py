"""Music onset analysis and looping beat positions."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Event

import numpy as np

from .media import MediaTools, number
from .project import Asset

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
