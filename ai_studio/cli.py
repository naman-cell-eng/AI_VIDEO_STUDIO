"""Automation interface for local generation, rendering and hardware diagnostics."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .director import PRESETS, generate
from .media import MediaTools
from .project import ENCODERS, FRAME_RATES, QUALITIES, RATIOS, RESOLUTIONS, Export, Project
from .project import StudioError, load_project, save_project
from .render import render


def _progress(quiet: bool):
    last = ("", -1)

    def report(ratio: float, message: str) -> None:
        nonlocal last
        percent = round(ratio * 100)
        if not quiet and (message != last[0] or abs(percent - last[1]) >= 5):
            print(f"{percent:3}%  {message}", file=sys.stderr)
            last = message, percent

    return report


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ai-studio", description=__doc__)
    root.add_argument("--verbose", action="store_true", help="Enable diagnostic logging.")
    commands = root.add_subparsers(dest="command")
    commands.add_parser("desktop", help="Launch the desktop editor.")
    commands.add_parser("doctor", help="Check FFmpeg and test NVIDIA H.264 encoding.")
    plan = commands.add_parser("generate", help="Analyze media and save an editable project.")
    plan.add_argument("media", type=Path, nargs="+")
    plan.add_argument("--project", type=Path, required=True)
    plan.add_argument("--music", type=Path)
    plan.add_argument("--preset", choices=PRESETS, default="Custom")
    plan.add_argument("--prompt", default="")
    plan.add_argument("--duration", type=float, default=30.0)
    plan.add_argument("--ratio", choices=RATIOS, default="16:9")
    plan.add_argument("--resolution", type=int, choices=RESOLUTIONS, default=1080)
    plan.add_argument("--fps", type=int, choices=FRAME_RATES, default=30)
    plan.add_argument("--quality", choices=QUALITIES, default="High")
    plan.add_argument("--encoder", choices=ENCODERS, default="Auto")
    plan.add_argument("--vision-model", type=Path)
    plan.add_argument("--subtitle-model", type=Path)
    plan.add_argument("--lut", type=Path)
    plan.add_argument("--quiet", action="store_true")
    export = commands.add_parser("render", help="Render a saved project to MP4.")
    export.add_argument("project", type=Path)
    export.add_argument("output", type=Path)
    export.add_argument("--preview", action="store_true")
    export.add_argument("--quiet", action="store_true")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)
    try:
        if args.command in (None, "desktop"):
            from .desktop import main as desktop_main
            return desktop_main()
        tools = MediaTools()
        if args.command == "doctor":
            print(f"FFmpeg:  {tools.ffmpeg}\nFFprobe: {tools.ffprobe}")
            tools.require_export_build()
            print("Required export encoders and filters: available")
            print("NVIDIA H.264 encoding:", "available" if tools.nvenc_available() else "unavailable · CPU fallback")
            return 0
        if args.command == "generate":
            assets = {}
            music = str(args.music.resolve()) if args.music else ""
            for path in args.media:
                try:
                    asset = tools.probe(path)
                    assets[asset.path] = asset
                    if asset.kind == "audio" and not music:
                        music = asset.path
                except StudioError as exc:
                    print(f"Skipped {path.name}: {exc}", file=sys.stderr)
            project = generate(Project(
                name=args.project.name.removesuffix(".studio.json"), assets=list(assets.values()),
                music=music, prompt=args.prompt, preset=args.preset, target=args.duration,
                export=Export(args.ratio, args.resolution, args.fps, args.quality, args.encoder),
                vision_model=str(args.vision_model.resolve()) if args.vision_model else "",
                subtitle_model=str(args.subtitle_model.resolve()) if args.subtitle_model else "",
                lut=str(args.lut.resolve()) if args.lut else "",
            ), tools, _progress(args.quiet))
            save_project(project, args.project)
            for note in project.notes:
                print(note, file=sys.stderr)
            print(args.project)
            return 0
        result = render(load_project(args.project), args.output, tools, preview=args.preview,
                        progress=_progress(args.quiet))
        print(f"{result.path} ({result.duration:.2f}s · {result.encoder})")
        return 0
    except StudioError as exc:
        print(f"AI Studio: {exc}", file=sys.stderr)
        return 1
    except ModuleNotFoundError as exc:
        print(f"AI Studio dependency missing: {exc}. Install requirements.txt.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("AI Studio: Cancelled.", file=sys.stderr)
        return 130
