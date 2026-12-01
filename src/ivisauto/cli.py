"""Command-line interface for the complete IVIS review workflow."""

import argparse
import json
import sys
import webbrowser
from pathlib import Path

from .config import ASSAYS, load_config, preset_path


def _input_options(parser: argparse.ArgumentParser, *, required: bool = True) -> None:
    sources = parser.add_mutually_exclusive_group(required=required)
    sources.add_argument("--ivis-dir", "--data-dir", type=Path, help="IVIS batch or *_SEQ directory")
    sources.add_argument("--sample-sheet", type=Path, help="CSV with sequence paths and labels")
    setting = parser.add_mutually_exclusive_group()
    setting.add_argument("--preset", choices=ASSAYS, help="Built-in assay")
    setting.add_argument("--config", type=Path, help="Custom assay YAML")


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="ivisauto", description="IVIS calibration, ROI review and reporting")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("list-assays", help="List the three built-in presets")
    inspect = commands.add_parser("inspect", help="Inspect metadata, calibration and acquisition quality")
    _input_options(inspect)
    outputs = inspect.add_mutually_exclusive_group()
    outputs.add_argument("--output", type=Path, help="Write JSON and a neighbouring sample_sheet.csv")
    outputs.add_argument("--output-dir", type=Path, help="Write inspect.json and sample_sheet.csv")

    preview = commands.add_parser("preview", help="Propose ROIs and render a QA subset")
    _input_options(preview)
    preview.add_argument("--output-dir", type=Path, required=True)
    preview.add_argument("--max-samples", type=int, default=4, help="Maximum sequences to preview (default: 4)")

    auto = commands.add_parser("run-auto", help="Propose ROIs and generate full-batch reports")
    _input_options(auto)
    auto.add_argument("--output-dir", type=Path, required=True)
    auto.add_argument("--export-living-image", action="store_true", help="Write a native Living Image review copy")

    reviewed = commands.add_parser("run-from-rois", help="Generate full-batch reports from a saved ROI document")
    _input_options(reviewed)
    reviewed.add_argument("--output-dir", type=Path, required=True)
    reviewed.add_argument("--rois", type=Path, required=True, help="ROI JSON or a Living Image review copy")

    editor = commands.add_parser("edit-rois", help="Launch the local browser ROI editor")
    _input_options(editor, required=False)
    editor.add_argument("--output-dir", type=Path, help="Output directory for a preloaded batch")
    editor.add_argument("--rois", type=Path, help="Start from ROI JSON or a Living Image review copy")
    editor.add_argument("--workspace-root", type=Path, help="Workspace for new batches (default: current directory)")
    editor.add_argument("--initial-path", type=Path, help="Prefill the import check when starting empty")
    editor.add_argument("--port", type=int, default=0, help="Loopback port (default: assign a free port)")
    editor.add_argument("--no-browser", action="store_true", help="Serve the editor without opening a browser")
    return cli


def _run(args: argparse.Namespace) -> int:
    if args.command == "list-assays":
        for name, mode in ASSAYS.items():
            print(f"{name}\t{mode}\t{preset_path(name)}")
        return 0

    from .io_ivis import read_sample_sheet, scan_sequences
    from .living_image_adapter import load_reviewed_rois
    from .pipeline import inspect_sequences, prepare_frame, run_analysis

    if args.command == "edit-rois":
        from .web_editor import create_server

        if not 0 <= args.port <= 65535:
            raise ValueError("--port must be in [0, 65535].")
        source = args.ivis_dir or args.sample_sheet
        if source is None and (args.output_dir is not None or args.rois is not None):
            raise ValueError("--output-dir and --rois require --ivis-dir or --sample-sheet.")
        if source is not None and args.output_dir is None:
            raise ValueError("--output-dir is required when opening a batch.")
        selected = args.config or (preset_path(args.preset) if args.preset else None)
        config = load_config(selected or preset_path("in_vivo_fluorescence_dir")) if source or selected else None
        frames = None
        if source is not None:
            sequences = scan_sequences(source) if args.ivis_dir else read_sample_sheet(source)
            frames = [prepare_frame(sequence, config) for sequence in sequences]
        with create_server(
            frames, config, args.output_dir, args.rois, port=args.port, workspace_root=args.workspace_root,
            initial_path=args.initial_path, config_path=selected if frames is None else None,
        ) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"ivisauto ROI editor: {url}", flush=True)
            try:
                if not args.no_browser:
                    webbrowser.open(url)
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        return 0

    config_path = args.config or preset_path(args.preset or "in_vivo_fluorescence_dir")
    config = load_config(config_path)
    sequences = scan_sequences(args.ivis_dir) if args.ivis_dir else read_sample_sheet(args.sample_sheet)
    if args.command == "inspect":
        path = args.output or (args.output_dir / "inspect.json" if args.output_dir else None)
        report = inspect_sequences(sequences, config, path)
        if path:
            print(f"{report['n_ready']}/{report['n_sequences']} calibration-ready sequences → {path}")
        else:
            print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
        return int(bool(report["errors"]))

    if args.command == "preview":
        if args.max_samples < 1:
            raise ValueError("--max-samples must be positive.")
        sequences = sequences[:args.max_samples]
    frames = [prepare_frame(sequence, config) for sequence in sequences]
    rois = load_reviewed_rois(args.rois, frames) if args.command == "run-from-rois" else None
    report = run_analysis(
        frames, config, args.output_dir, rois, preview=args.command == "preview",
        export_living_image=args.command == "run-auto" and args.export_living_image, config_path=config_path,
    )
    print(f"{report['n_sequences']} sequences, {report['n_rois']} ROIs → {args.output_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    try:
        return _run(args)
    except (OSError, ValueError) as exc:
        print(f"ivisauto: {exc}", file=sys.stderr)
        return 1
