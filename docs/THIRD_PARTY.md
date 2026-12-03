# Dependencies, optional models and licenses

## Runtime software

| Component | Role | Upstream licensing |
| --- | --- | --- |
| FFmpeg and FFprobe | External media tools | [LGPL 2.1 or later, with GPL configurations depending on the build](https://ffmpeg.org/legal.html) |
| Qt for Python / PySide6 | Desktop widgets and playback | [LGPLv3, GPLv3, or commercial](https://doc.qt.io/qtforpython-6/) |
| OpenCV | Video metrics and bundled frontal-face cascade | [Apache 2.0 for current OpenCV](https://opencv.org/license/) |
| NumPy | Frame and audio analysis | [BSD 3-Clause and bundled notices](https://github.com/numpy/numpy/blob/main/LICENSE.txt) |
| Pillow | Image adapter for semantic inference | [Pillow license and attributions](https://github.com/python-pillow/Pillow/blob/main/LICENSE) |
| pytest | Development tests | [MIT](https://github.com/pytest-dev/pytest/blob/main/LICENSE) |

Inspect the license and notices for the particular installed or redistributed binary, including its bundled components. AI Studio invokes FFmpeg as a separate executable. The Windows setup uses a build with the libx264 encoder. NVENC support uses a compatible FFmpeg build and separately installed NVIDIA drivers.

## Optional CLIP scene labels

1. In the project environment install CPU PyTorch and the optional vision dependencies. CPU inference leaves the GPU available for video encoding.

   ```powershell
   python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
   python -m pip install -e ".[vision]"
   ```

2. Obtain a Transformers-format CLIP model directory with its processor, tokenizer, config, and weights. An example is [CLIP ViT-B/32](https://huggingface.co/openai/clip-vit-base-patch32).
3. In **Settings → Local CLIP model**, select that directory before generating an edit.

Transformers uses [Apache 2.0](https://github.com/huggingface/transformers/blob/main/LICENSE). PyTorch uses a [BSD-style license with notices](https://github.com/pytorch/pytorch/blob/main/LICENSE). Check the model card and license for your chosen checkpoint separately.

## Optional automatic subtitles

1. From the project environment run `python -m pip install -e ".[subtitles]"`.
2. Obtain a CTranslate2-format Faster-Whisper model directory. Use [Faster-Whisper tiny](https://huggingface.co/Systran/faster-whisper-tiny) for multilingual speech or [tiny.en](https://huggingface.co/Systran/faster-whisper-tiny.en) for English.
3. Select the folder under **Settings → Local Whisper model**. Captions, when detected, appear as an MP4 subtitle track on final export. Player support for showing that track varies.

[Faster-Whisper](https://github.com/SYSTRAN/faster-whisper/blob/master/LICENSE) and [CTranslate2](https://github.com/OpenNMT/CTranslate2/blob/master/LICENSE) use MIT licenses. Refer to the checkpoint license and notices for the model files.

Model downloads happen separately from editing. Both adapters accept existing folders and load in local-only mode. Audio and video are processed locally.
