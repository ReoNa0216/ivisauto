"""Orchestrate inspection, preview, and repeatable batch reporting."""

import re
import sys
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .calibration import CalibratedImage, align_image, calibrate_sequence
from .config import AssayConfig
from .io_ivis import Sequence, ensure_output_outside_inputs, natural_key, read_tiff, write_sample_sheet
from .living_image_adapter import export_living_image_copy
from .plotting import plot_montage, plot_organ_distribution, plot_preview, plot_timecourse, shared_limits
from .quantify import quantify_rois, validate_roi_grid
from .reporting import biological_observations, qa_notes, sequence_metadata, summarize, write_reports
from .roi_schema import DisplayLimits, ROISet, encode_rois, save_rois, write_json
from .segmentation import propose_rois


Channel = tuple[str, float | None, float | None]


@dataclass(frozen=True)
class Frame:
    sequence: Sequence
    calibrated: CalibratedImage
    photograph: np.ndarray


def prepare_frame(sequence: Sequence, config: AssayConfig) -> Frame:
    try:
        image = calibrate_sequence(sequence, config.calibration_scale_factor)
        photograph = sequence.file("photograph.TIF")
        if photograph is None:
            raise ValueError("Missing photograph.TIF.")
        photo = align_image(read_tiff(photograph), image.signal.shape).astype(np.float32)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{sequence.seq_id}: {exc}") from exc
    return Frame(sequence, image, photo)


@contextmanager
def staged_outputs(target: Path, sequences: list[Sequence]):
    target = ensure_output_outside_inputs(target, sequences)
    target.mkdir(parents=True, exist_ok=True)
    temporary = TemporaryDirectory(dir=target, prefix=".ivisauto-", delete=False)
    preserve_backup = False
    try:
        staging = Path(temporary.name) / "new"
        backup = Path(temporary.name) / "old"
        staging.mkdir()
        backup.mkdir()
        yield staging
        files = sorted(staging.iterdir(), key=lambda path: (path.name == "reporting_audit.json", path.name))
        for path in files:
            ensure_output_outside_inputs(target / path.name, sequences, protect_ancestors=True)
        # The lock stops another process from replacing the same set of reports concurrently.
        lock = target / ".ivisauto-publish.lock"
        with lock.open("x", encoding="ascii"):
            pass
        moved, installed = [], []
        try:
            for path in files:
                destination = target / path.name
                if destination.exists() or destination.is_symlink():
                    previous = backup / path.name
                    destination.rename(previous)
                    moved.append((previous, destination))
                path.rename(destination)
                installed.append((destination, path))
        except OSError:
            try:
                for destination, path in reversed(installed):
                    destination.rename(path)
                for previous, destination in reversed(moved):
                    previous.rename(destination)
            except OSError as exc:
                preserve_backup = True
                raise OSError(f"Could not restore previous reports. Recovery copies are in {backup}.") from exc
            raise
        finally:
            lock.unlink()
    finally:
        if not preserve_backup:
            temporary.cleanup()


def inspect_sequences(
    sequences: list[Sequence], config: AssayConfig, output_path: Path | None = None, *,
    ready_frames: list[Frame] | None = None,
) -> dict:
    metadata, errors, notes = [], [], []
    for sequence in sequences:
        try:
            frame = prepare_frame(sequence, config)
        except ValueError as exc:
            errors.append({"seq_id": sequence.seq_id, "error": str(exc)})
        else:
            metadata.append(sequence_metadata(sequence, frame.calibrated))
            notes.extend(qa_notes(sequence, frame.calibrated, [], [], check_rois=False))
            if ready_frames is not None:
                ready_frames.append(frame)
    report = {"assay": config.assay, "sequences": metadata, "errors": errors, "qa_notes": notes,
              "n_sequences": len(sequences), "n_ready": len(metadata)}
    if output_path is not None:
        if output_path.name.casefold() == "sample_sheet.csv":
            raise ValueError("Choose a name distinct from sample_sheet.csv for the inspection report.")
        with staged_outputs(output_path.parent, sequences) as staging:
            ensure_output_outside_inputs(output_path, sequences, protect_ancestors=True)
            write_json(staging / output_path.name, report)
            write_sample_sheet(staging / "sample_sheet.csv", sequences)
    return report


def automatic_rois(frames: list[Frame], config: AssayConfig) -> tuple[dict[str, ROISet], dict[str, list[str]]]:
    document, notes = {}, {}
    for frame in frames:
        image = frame.calibrated
        height, width = image.signal.shape
        seq_id = frame.sequence.seq_id
        proposed, notes[seq_id] = propose_rois(frame.photograph, image.signal, frame.sequence.labels, config)
        document[seq_id] = ROISet(width, height, image.capture.fov_cm, proposed)
    return document, notes


def validate_document(frames: list[Frame], document: dict[str, ROISet]) -> None:
    seq_ids = {frame.sequence.seq_id for frame in frames}
    if document.keys() != seq_ids:
        missing = ", ".join(sorted(seq_ids - document.keys())) or "none"
        extra = ", ".join(sorted(document.keys() - seq_ids)) or "none"
        raise ValueError(f"ROI sequence IDs must match the input. Missing: {missing}. Extra: {extra}.")
    for frame in frames:
        try:
            validate_roi_grid(frame.calibrated, document[frame.sequence.seq_id])
        except ValueError as exc:
            raise ValueError(f"{frame.sequence.seq_id}: {exc}") from exc


def channel_frames(frames: list[Frame]) -> dict[Channel, list[Frame]]:
    grouped = defaultdict(list)
    for frame in frames:
        grouped[frame.calibrated.channel].append(frame)
    return dict(grouped)


def display_by_channel(frames: list[Frame], rois: dict[str, ROISet],
                       config: AssayConfig) -> dict[Channel, DisplayLimits]:
    result = {}
    rack_fraction = config.segmentation.rack_fraction if config.mode == "in_vivo_multi_mouse" else 0.0
    for channel, frames_in_channel in channel_frames(frames).items():
        overrides = {rois[frame.sequence.seq_id].display for frame in frames_in_channel
                     if frame.sequence.seq_id in rois}
        overrides.discard(None)
        if len(overrides) > 1:
            raise ValueError(f"Conflicting display limits for {channel}; use one scale per channel.")
        result[channel] = next(iter(overrides)) if overrides else shared_limits(
            (frame.calibrated for frame in frames_in_channel), config.plotting, rack_fraction=rack_fraction,
        )
    return result


def _sequence_filename(seq_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", seq_id).strip("._")[:64]
    return f"qa_{safe}_{sha256(seq_id.encode('utf-8')).hexdigest()[:10]}.png"


def _write_editor_launcher(directory: Path, config_path: Path | None) -> None:
    template = Path(__file__).with_name("_editor_launcher.bat").read_text(encoding="utf-8")
    defaults = []
    if sys.executable and Path(sys.executable).is_file():
        executable = sys.executable.replace("%", "%%")
        defaults.append(f'set "ivisauto_generated_python={executable}"')
    if config_path is not None:
        path = str(config_path.resolve()).replace("%", "%%")
        defaults.append(f'set "ivisauto_config={path}"')
    launcher = template.replace("rem IVISAUTO_GENERATED_DEFAULTS", "\n".join(defaults))
    (directory / "打开ROI微调器.bat").write_text(launcher, encoding="utf-8", newline="\r\n")


def initialize_review_batch(
    output_dir: Path, inputs: list[Sequence], frames: list[Frame],
    rois: dict[str, ROISet], config: AssayConfig, config_path: Path | None,
) -> None:
    output_dir = ensure_output_outside_inputs(output_dir, inputs, protect_ancestors=True)
    # Reserve a fresh directory before staging, including when another editor selects the same name.
    output_dir.mkdir(parents=True, exist_ok=False)
    try:
        with staged_outputs(output_dir, inputs) as staging:
            write_sample_sheet(staging / "sample_sheet.csv", (frame.sequence for frame in frames))
            _write_editor_launcher(staging, config_path)
            write_json(staging / "rois.json", {**encode_rois(rois), "assay": config.assay, "mode": config.mode})
    except (OSError, ValueError):
        if not any(output_dir.iterdir()):
            output_dir.rmdir()
        raise


def quantify_frame(frame: Frame, roi_set: ROISet, config: AssayConfig,
                   segmentation_notes: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    sequence, image = frame.sequence, frame.calibrated
    rows = quantify_rois(sequence.seq_id, image, roi_set)
    notes = qa_notes(sequence, image, rows, segmentation_notes or [])
    if config.mode != "in_vivo_multi_mouse":
        notes.extend({
            "seq_id": sequence.seq_id, "roi_id": row["roi_id"], "severity": "review",
            "code": "missing_organ_label", "detail": "Enter the organ name before organ summaries.",
        } for row in rows if not row["is_background"] and not row["organ"])
    return rows, notes


def summarize_measurements(measurements: list[dict], repeats: set[str],
                           config: AssayConfig) -> tuple[list[dict], list[dict], list[dict]]:
    observations = biological_observations(measurements, repeats)
    live = summarize(observations, organ=False) if config.mode == "in_vivo_multi_mouse" else []
    return observations, live, summarize(observations, organ=True)


def run_analysis(
    frames: list[Frame], config: AssayConfig, output_dir: Path,
    document: dict[str, ROISet] | None = None, *, preview: bool = False,
    export_living_image: bool = False, config_path: Path | None = None,
) -> dict:
    if document is None:
        rois, hints = automatic_rois(frames, config)
        roi_source = "auto"
    else:
        validate_document(frames, document)
        rois, hints, roi_source = document, {}, "reviewed"
    display = display_by_channel(frames, rois, config)
    sequences = [frame.sequence for frame in frames]
    metadata = [sequence_metadata(frame.sequence, frame.calibrated) for frame in frames]
    notes, measurements, figures = [], [], []
    audit = {
        "version": 1, "assay": config.assay, "mode": config.mode, "roi_source": roi_source,
        "calibration_scale_factor": config.calibration_scale_factor, "sequences": metadata,
        "figures": figures, "qa_notes": notes, "n_sequences": len(sequences),
        "excluded_repeat_seq_ids": [sequence.seq_id for sequence in sequences if sequence.labels.is_repeat],
    }
    with staged_outputs(output_dir, sequences) as staging:
        (staging / "figures" / "qa").mkdir(parents=True)
        write_sample_sheet(staging / "sample_sheet.csv", sequences)
        if preview or document is None:
            _write_editor_launcher(staging, config_path)
        if export_living_image:
            export_living_image_copy(frames, rois, display, staging)
        for frame in frames:
            sequence, image = frame.sequence, frame.calibrated
            limits = display[image.channel]
            roi_set = rois[sequence.seq_id]
            rows, frame_notes = quantify_frame(frame, roi_set, config, hints.get(sequence.seq_id))
            notes.extend(frame_notes)
            measurements.extend(rows)
            path = f"figures/qa/{_sequence_filename(sequence.seq_id)}"
            plot_preview(staging / path, frame, roi_set, rows, limits, config.plotting)
            figures.append({"kind": "qa", "seq_ids": [sequence.seq_id], "path": path,
                            "unit": image.unit, **vars(limits)})
        audit["n_rois"] = len(measurements)
        if preview:
            save_rois(staging / "rois.json", rois)
            write_json(staging / "preview.json", audit)
        else:
            observations, live, organs = summarize_measurements(measurements, set(audit["excluded_repeat_seq_ids"]), config)
            _batch_figures(staging, frames, rois, config, display, live, observations, figures)
            write_reports(staging, metadata, measurements, live, organs, notes, rois, audit)
    return audit


def _batch_figures(staging: Path, frames: list[Frame], rois: dict[str, ROISet], config: AssayConfig,
                   display: dict[Channel, DisplayLimits], live: list[dict], observations: list[dict],
                   figures: list[dict]) -> None:
    def channel_key(row: dict) -> Channel:
        return row["quantity"], row["excitation_nm"], row["emission_nm"]

    for index, (channel, items) in enumerate(channel_frames(frames).items(), 1):
        image = items[0].calibrated
        ordered = sorted(items, key=lambda frame: (
            natural_key(frame.sequence.labels.timepoint), natural_key(frame.sequence.seq_id),
        ))
        limits = display[channel]
        for page, offset in enumerate(range(0, len(ordered), 12), 1):
            panels = [(frame, rois[frame.sequence.seq_id]) for frame in ordered[offset:offset + 12]]
            path = f"figures/montage_{index:02d}_{page:02d}.png"
            plot_montage(staging / path, panels, limits, config.plotting)
            figures.append({"kind": "montage", "seq_ids": [frame.sequence.seq_id for frame, _ in panels],
                            "path": path, "channel": channel, "unit": image.unit, **vars(limits)})
        live_rows = [row for row in live if channel_key(row) == channel]
        if live_rows:
            path = f"figures/timecourse_{index:02d}.png"
            plot_timecourse(staging / path, live_rows, image.total_unit)
            figures.append({"kind": "timecourse", "path": path, "channel": channel, "unit": image.total_unit})
        organ_by_time = defaultdict(list)
        for row in observations:
            if row["organ"] and channel_key(row) == channel:
                organ_by_time[row["timepoint"]].append(row)
        for slot, (timepoint, organ_rows) in enumerate(organ_by_time.items(), 1):
            path = f"figures/organs_{index:02d}_{slot:02d}.png"
            plot_organ_distribution(staging / path, organ_rows, image.total_unit)
            figures.append({"kind": "organs", "path": path, "channel": channel, "timepoint": timepoint,
                            "unit": image.total_unit})
