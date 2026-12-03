"""Optional CPU transcription of source speech on the exported cut."""

from __future__ import annotations

import wave
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from textwrap import fill
from threading import Event
from typing import TYPE_CHECKING, Iterable

import numpy as np

from .audio import write_camera_audio
from .media import MediaTools, Progress, check_cancel
from .project import Cancelled, StudioError

if TYPE_CHECKING:
    from .timeline import TimelineCut

SPEECH_RATE = 16000


@dataclass(frozen=True)
class Caption:
    start: float
    end: float
    text: str


def transcribe(model_path: Path, audio: Path, cancel: Event | None) -> Iterable[Caption]:
    directory = model_path.expanduser().resolve()
    required = ("config.json", "model.bin", "tokenizer.json")
    has_vocabulary = any((directory / name).is_file() for name in ("vocabulary.txt", "vocabulary.json"))
    if not has_vocabulary or not all((directory / name).is_file() for name in required):
        raise StudioError("Select a complete Faster-Whisper folder with config.json, model.bin, tokenizer.json "
                          "and its vocabulary file.")
    try:
        from faster_whisper import WhisperModel
    except (ImportError, OSError) as exc:
        raise StudioError("Install the optional AI Studio captions dependencies.") from exc
    check_cancel(cancel)
    try:
        model = WhisperModel(str(directory), device="cpu", compute_type="int8", cpu_threads=4,
                             local_files_only=True)
        # The assembled file is already 16 kHz mono PCM. Passing samples avoids
        # decoding the same signal again through the model's optional PyAV API.
        with wave.open(str(audio), "rb") as handle:
            samples = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
        waveform = samples.astype(np.float32) / 32768
        segments, _ = model.transcribe(waveform, beam_size=1, vad_filter=True)
        for segment in segments:
            check_cancel(cancel)
            yield Caption(segment.start, segment.end, segment.text)
    except Cancelled:
        raise
    except Exception as exc:
        raise StudioError(f"The local Whisper model could not transcribe the source audio: {exc}") from exc


def _timestamp(milliseconds: int) -> str:
    seconds, millis = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"


def write_srt(captions: Iterable[Caption], duration: Fraction, output: Path) -> int:
    limit = round(duration * 1000)
    count = previous = 0
    with output.open("w", encoding="utf-8", newline="\n") as handle:
        for caption in captions:
            text = " ".join(caption.text.split())
            if not text:
                continue
            start = max(previous, round(caption.start * 1000), 0)
            end = min(limit, round(caption.end * 1000))
            if start >= end:
                continue
            count += 1
            handle.write(f"{count}\n{_timestamp(start)} --> {_timestamp(end)}\n{fill(text, width=42)}\n\n")
            previous = end
    return count


def prepare_captions(cuts: list[TimelineCut], fps: int, tools: MediaTools, model: str, stage: Path,
                     progress: Progress, cancel: Event | None) -> tuple[Path | None, str]:
    wavefile = stage / "speech.wav"
    progress(.91, "Preparing source speech for subtitles")
    if not write_camera_audio(cuts, fps, wavefile, tools, sample_rate=SPEECH_RATE, channels=1, cancel=cancel):
        return None, "No source audio was available for subtitles."
    progress(.94, "Transcribing speech with the local CPU model")
    output = stage / "captions.srt"
    duration = Fraction(cuts[-1].offset + cuts[-1].frames, fps)
    count = write_srt(transcribe(Path(model), wavefile, cancel), duration, output)
    if not count:
        return None, "The local model did not detect any captionable speech in the cut."
    return output, f"Generated {count} subtitle cues."
