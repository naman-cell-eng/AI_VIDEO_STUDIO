"""Build local, editable rough cuts for DaVinci Resolve Free."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .delivery import ENCODERS, FRAMING, LOOKS, TRANSITIONS, DeliveryOptions, render_mp4
from .director import PRESETS
from .media import MEDIA_EXTENSIONS, MediaTools
from .project import FRAME_RATES, RATIOS, RESOLUTIONS, Export, Project, StudioError, load_project, save_project
from .resolve import export_resolve, prepare_resolve
from .resolve_diagnostics import check_timeline, make_demo


def _progress(quiet: bool):
    last = ("", -1)

    def report(ratio: float, message: str) -> None:
        nonlocal last
        percent = round(ratio * 100)
        if not quiet and (message != last[0] or abs(percent - last[1]) >= 5):
            print(f"{percent:3}%  {message}", file=sys.stderr)
            last = message, percent

    return report


def _new_project(args: argparse.Namespace, tools: MediaTools) -> Project:
    assets = {}
    music = str(args.music.resolve()) if args.music else ""
    for item in args.media:
        if item.is_dir():
            paths = sorted(path for path in item.iterdir()
                           if path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS)
        else:
            paths = [item]
        for path in paths:
            try:
                asset = tools.probe(path)
                assets[asset.path] = asset
                if asset.kind == "audio" and not music:
                    music = asset.path
            except StudioError as exc:
                print(f"Skipped {path.name}: {exc}", file=sys.stderr)
    return Project(
        name=args.output.stem, assets=list(assets.values()), music=music, prompt=args.prompt,
        preset=args.preset, target=args.duration, export=Export(args.ratio, args.resolution, args.fps),
        vision_model=str(args.vision_model.resolve()) if args.vision_model else "",
        subtitle_model=str(args.subtitle_model.resolve()) if args.subtitle_model else "",
        keep_source_audio=args.keep_source_audio, prepare_media=args.prepare_media,
    )


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ai-studio", description=__doc__)
    root.add_argument("--verbose", action="store_true", help="Enable diagnostic logging.")
    commands = root.add_subparsers(dest="command")
    commands.add_parser("desktop", help="Launch AI Studio for Resolve Free.")
    commands.add_parser("doctor", help="Check FFmpeg and FFprobe.")
    check = commands.add_parser("check-resolve", help="Check timeline structure and on-disk media references.")
    check.add_argument("timeline", type=Path)
    check.add_argument("--probe", action="store_true", help="Inspect codecs and stream metadata with FFprobe.")
    demo = commands.add_parser("resolve-demo", help="Generate a 30-second Resolve import test with synthetic media.")
    demo.add_argument("directory", type=Path, help="New folder in an existing directory.")
    demo.add_argument("--quiet", action="store_true")
    resolve = commands.add_parser("resolve", help="Plan a reel and write an editable Resolve timeline.")
    resolve.add_argument("media", type=Path, nargs="+", help="Source media paths or folders.")
    resolve.add_argument("--music", type=Path)
    resolve.add_argument("--preset", choices=PRESETS, default="Cinematic")
    resolve.add_argument("--prompt", default="")
    resolve.add_argument("--duration", type=float, default=30.0)
    resolve.add_argument("--ratio", choices=RATIOS, default="9:16")
    resolve.add_argument("--resolution", type=int, choices=RESOLUTIONS, default=1080)
    resolve.add_argument("--fps", type=int, choices=FRAME_RATES, default=30)
    resolve.add_argument("--vision-model", type=Path)
    resolve.add_argument("--subtitle-model", type=Path, help="Optional local Faster-Whisper model folder.")
    resolve.add_argument("--output", type=Path, required=True, help="Destination .xml or .fcpxml timeline.")
    resolve.add_argument("--project", type=Path, help="Optionally save the AI Studio source list and plan.")
    resolve.add_argument("--keep-source-audio", action="store_true")
    resolve.add_argument("--prepare-media", action="store_true", help="Prepare compatible copies of selected sources.")
    resolve.add_argument("--quiet", action="store_true")
    interchange = commands.add_parser("export-resolve", help="Export the cuts from a saved AI Studio plan.")
    interchange.add_argument("project", type=Path)
    interchange.add_argument("output", type=Path)
    interchange.add_argument("--keep-source-audio", action=argparse.BooleanOptionalAction, default=None)
    interchange.add_argument("--prepare-media", action=argparse.BooleanOptionalAction, default=None)
    interchange.add_argument("--quiet", action="store_true")
    delivery = commands.add_parser("export-mp4", help="Render a saved plan as a local SDR MP4.")
    delivery.add_argument("project", type=Path)
    delivery.add_argument("output", type=Path)
    delivery.add_argument("--encoder", choices=ENCODERS, default=DeliveryOptions.encoder,
                          help="CPU by default. Auto tests NVIDIA encoding and falls back to CPU.")
    delivery.add_argument("--look", choices=("auto", *LOOKS), default=DeliveryOptions.look)
    delivery.add_argument("--transition", choices=TRANSITIONS, default=DeliveryOptions.transition)
    delivery.add_argument("--framing", choices=FRAMING, default=DeliveryOptions.framing)
    delivery.add_argument("--quiet", action="store_true")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)
    try:
        if args.command in (None, "desktop"):
            from .desktop import main as desktop_main
            return desktop_main()
        if args.command == "check-resolve":
            check = check_timeline(args.timeline, tools=MediaTools() if args.probe else None)
            for line in check.lines():
                print(line)
            return int(bool(check.problems))
        tools = MediaTools()
        if args.command == "doctor":
            tools.check_media_tools()
            print(f"FFmpeg:  {tools.ffmpeg}\nFFprobe: {tools.ffprobe}")
            return 0
        report = _progress(args.quiet)
        if args.command == "resolve-demo":
            demo = make_demo(args.directory, tools, progress=report)
            print(f"Import this timeline in Resolve: {demo.path}")
            return 0
        if args.command == "export-mp4":
            project = load_project(args.project)
            options = DeliveryOptions(encoder=args.encoder, look=args.look, transition=args.transition,
                                      framing=args.framing)
            delivery = render_mp4(project, args.output, tools, options, progress=report)
            for note in delivery.notes:
                print(note, file=sys.stderr)
            print(f"{delivery.path} ({float(delivery.duration):.3f}s · {delivery.frames} frames · {delivery.encoder})")
            return 0
        if args.command == "resolve":
            project, result = prepare_resolve(_new_project(args, tools), args.output, tools, progress=report)
            if args.project:
                save_project(project, args.project)
        else:
            project = load_project(args.project)
            if args.prepare_media is not None:
                project.prepare_media = args.prepare_media
            result = export_resolve(project, args.output, tools, keep_source_audio=args.keep_source_audio,
                                    progress=report)
        for note in [*project.notes, *result.notes]:
            print(note, file=sys.stderr)
        print(f"{result.path} ({result.frames / result.fps:.3f}s · {result.shots} shots)")
        if result.soundtrack:
            print(f"Soundtrack: {result.soundtrack}")
        if result.captions:
            print(f"Subtitles: {result.captions}")
        if result.media_folder:
            print(f"Prepared media: {result.media_folder}")
        return 0
    except (StudioError, OSError) as exc:
        print(f"AI Studio: {exc}", file=sys.stderr)
        return 1
    except ModuleNotFoundError as exc:
        print(f"AI Studio dependency missing: {exc}. Install requirements.txt.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("AI Studio: Cancelled.", file=sys.stderr)
        return 130
