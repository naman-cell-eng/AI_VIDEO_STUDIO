"""Optional model adapters. Both accept existing local model directories."""

from pathlib import Path
from threading import Event

from .media import check_cancel
from .project import Cancelled, StudioError

VISUAL_LABELS = (
    "landscape", "city", "architecture", "portrait", "people", "product", "food",
    "sports", "animals", "water", "sunset", "nature", "vehicle", "indoor", "night",
)


def model_directory(path: str, label: str) -> Path:
    directory = Path(path).expanduser().resolve()
    if not directory.is_dir():
        raise StudioError(f"{label} needs an existing local model directory.")
    return directory


class LocalVision:
    def __init__(self, path: str) -> None:
        directory = model_directory(path, "Semantic analysis")
        try:
            import torch
            from transformers import CLIPModel, CLIPProcessor

            self.torch = torch
            self.processor = CLIPProcessor.from_pretrained(directory, local_files_only=True)
            self.model = CLIPModel.from_pretrained(directory, local_files_only=True).to("cpu").eval()
        except Exception as exc:
            raise StudioError(f"Could not load the local CLIP model: {exc}") from exc

    def classify(self, frames: list, cancel: Event | None = None) -> list[tuple[str, ...]]:
        labels: list[tuple[str, ...]] = []
        for index in range(0, len(frames), 4):
            check_cancel(cancel)
            batch = self.processor(
                text=[f"a photograph of {label}" for label in VISUAL_LABELS],
                images=frames[index:index + 4], return_tensors="pt", padding=True,
            )
            with self.torch.inference_mode():
                top = self.model(**batch).logits_per_image.topk(3, dim=1).indices.tolist()
            labels.extend(tuple(VISUAL_LABELS[item] for item in row) for row in top)
        return labels


def _stamp(seconds: float) -> str:
    millis = max(0, round(seconds * 1000))
    hours, millis = divmod(millis, 3600000)
    minutes, millis = divmod(millis, 60000)
    seconds_int, millis = divmod(millis, 1000)
    return f"{hours:02}:{minutes:02}:{seconds_int:02},{millis:03}"


def transcribe(model_path: str, waveform: Path, destination: Path, cancel: Event | None) -> bool:
    model = model_directory(model_path, "Automatic subtitles")
    try:
        from faster_whisper import WhisperModel

        check_cancel(cancel)
        whisper = WhisperModel(str(model), device="cpu", compute_type="int8", cpu_threads=4,
                               local_files_only=True)
        segments, _ = whisper.transcribe(str(waveform), beam_size=3, vad_filter=True)
        count = 0
        with destination.open("w", encoding="utf-8") as handle:
            for segment in segments:
                check_cancel(cancel)
                caption = " ".join(segment.text.split())
                if caption and segment.end > segment.start:
                    count += 1
                    handle.write(f"{count}\n{_stamp(segment.start)} --> {_stamp(segment.end)}\n{caption}\n\n")
        return bool(count)
    except Cancelled:
        raise
    except Exception as exc:
        raise StudioError(f"Local subtitle transcription failed: {exc}") from exc
