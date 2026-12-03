"""Optional local semantic scene labels."""

from pathlib import Path
from threading import Event

from .media import check_cancel
from .project import StudioError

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
