# Dependencies and optional models

| Component | Role | Upstream licensing |
| --- | --- | --- |
| FFmpeg and FFprobe | External media utilities | [LGPL 2.1 or later, with GPL configurations depending on the build](https://ffmpeg.org/legal.html) |
| Qt for Python / PySide6 Essentials | Desktop widgets | [LGPLv3, GPLv3, or commercial](https://doc.qt.io/qtforpython-6/) |
| OpenCV | Video metrics and frontal-face cascade | [Apache 2.0 for current OpenCV](https://opencv.org/license/) |
| NumPy | Frame and audio analysis | [BSD 3-Clause and bundled notices](https://github.com/numpy/numpy/blob/main/LICENSE.txt) |
| Pillow | Optional model image input | [Pillow license and attributions](https://github.com/python-pillow/Pillow/blob/main/LICENSE) |
| pytest | Tests | [MIT](https://github.com/pytest-dev/pytest/blob/main/LICENSE) |

## Optional CLIP scene labels

1. In the project's activated environment, install CPU PyTorch and the vision extra:

   ```powershell
   python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
   python -m pip install -e ".[vision]"
   ```

2. Obtain a Transformers-format CLIP folder with its processor, tokenizer, configuration and weights. See [CLIP ViT-B/32](https://huggingface.co/openai/clip-vit-base-patch32) for an example.
3. Choose the folder in AI Studio or use `--vision-model PATH`. CLIP runs on the CPU and uses local-only loading. Review the checkpoint's own model card and license before using it.

Transformers uses [Apache 2.0](https://github.com/huggingface/transformers/blob/main/LICENSE). PyTorch uses a [BSD-style license with notices](https://github.com/pytorch/pytorch/blob/main/LICENSE).
