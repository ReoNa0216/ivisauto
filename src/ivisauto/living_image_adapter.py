"""Read and write native Living Image ROI sections on the acquisition grid."""

import re
from dataclasses import replace
from pathlib import Path
from shutil import copytree
from typing import TYPE_CHECKING

from .io_ivis import decode_metadata_text, ensure_output_outside_inputs, find_file
from .roi_schema import ROI, ROISet, load_rois

if TYPE_CHECKING:
    from .pipeline import Channel, Frame
    from .roi_schema import DisplayLimits


COPY_DIRECTORY = "living_image_copy"
ROI_FILE = "AnalyzedClickInfo.txt"
NATIVE_WIDTH = 1920
SECTION = re.compile(r"^\*\*\*\s*([^:]+):")


def _section(lines: list[str], name: str) -> tuple[int, int] | None:
    start = None
    for index, line in enumerate(lines):
        match = SECTION.match(line.lstrip("\ufeff \t"))
        if match:
            if start is not None:
                return start, index
            if match[1].strip().casefold() == name.casefold():
                start = index + 1
    return (start, len(lines)) if start is not None else None


def _background(roi_type: str) -> bool:
    return roi_type.casefold() in {"background", "bkg"}


def parse_analyzed_click_rois(path: Path, signal_shape: tuple[int, int], fov_cm: float) -> tuple[ROI, ...]:
    content, _ = decode_metadata_text(path.read_bytes())
    lines = content.splitlines()
    bounds = _section(lines, "ROIs")
    if bounds is None:
        raise ValueError(f"Missing *** ROIs: section in {path}.")
    rois = []
    for line in lines[slice(*bounds)]:
        match = re.fullmatch(r"\s*(ROI\s+\d+)\s*:\s*(.*)", line, re.IGNORECASE)
        if not match:
            continue
        fields = {}
        for field in match[2].split(";"):
            name, sep, value = field.partition("=")
            if sep:
                fields[name.strip().casefold()] = value.strip()
        try:
            scale = float(fields["cm per pixel"]) * signal_shape[1] / fov_cm
            if scale <= 0:
                raise ValueError("cm per pixel must be positive.")
            cx, cy, width, height = (float(fields[name]) * scale for name in ("xc", "yc", "width", "height"))
            angle = float(fields.get("angle", "0"))
            kind = fields["shape"].casefold()
            if kind == "circle":
                shape = "ellipse"
                geometry = dict(cx=cx, cy=cy, rx=width / 2, ry=height / 2, angle_deg=angle)
            elif kind in {"square", "rectangle"}:
                shape = "rect"
                geometry = dict(x=cx - width / 2, y=cy - height / 2, width=width, height=height, angle_deg=angle)
            else:
                raise ValueError(f"Unsupported Living Image shape: {fields['shape']!r}")
            roi_type = fields.get("roi type", "")
            rois.append(ROI.from_dict({
                "id": match[1], "shape": shape, "geometry_px": geometry,
                "label": fields.get("label", ""), "mouse_id": fields.get("subject id", ""),
                "roi_type": roi_type, "is_background": _background(roi_type), "source": "living_image",
            }))
        except (KeyError, ValueError) as exc:
            raise ValueError(f"{path}, {match[1]}: {exc}") from exc
    if len({roi.id for roi in rois}) != len(rois):
        raise ValueError(f"Duplicate ROI IDs in {path}.")
    return tuple(rois)


def load_reviewed_rois(path: Path, frames: list["Frame"]) -> dict[str, ROISet]:
    if path.suffix.casefold() == ".json" and path.is_file():
        return load_rois(path)
    path = path.resolve(strict=True)
    if path.is_file():
        candidates = [path] if path.name.casefold() == ROI_FILE.casefold() else []
    else:
        candidates = sorted(path.rglob(ROI_FILE, case_sensitive=False))
    candidates = [file for file in candidates if file.is_file()]
    if not candidates:
        raise ValueError(f"No {ROI_FILE} found in {path}.")
    document = {}
    for frame in frames:
        sequence, image = frame.sequence, frame.calibrated
        relative = sequence.click_dir.relative_to(sequence.sequence_dir)
        names = (sequence.seq_id, sequence.sequence_dir.name)
        matches = []
        for name in names:
            parts = tuple(part.casefold() for part in (Path(name) / relative / ROI_FILE).parts)
            matches = [file for file in candidates if tuple(
                part.casefold() for part in file.parts[-len(parts):]
            ) == parts]
            if matches:
                break
        if not matches and len(frames) == len(candidates) == 1:
            matches = candidates
        if len(matches) != 1:
            raise ValueError(f"Expected one {ROI_FILE} for {sequence.seq_id} in {path}; found {len(matches)}.")
        height, width = image.signal.shape
        labels = sequence.labels
        rois = parse_analyzed_click_rois(matches[0], image.signal.shape, image.capture.fov_cm)
        rois = tuple(replace(roi, group=labels.group, organ=labels.organ, timepoint=labels.timepoint) for roi in rois)
        document[sequence.seq_id] = ROISet(width, height, image.capture.fov_cm, rois)
    return document


def _native_roi(roi: ROI, index: int, grid: ROISet) -> str:
    g = roi.geometry_px
    if roi.shape == "ellipse":
        shape, cx, cy, width, height = "Circle", g["cx"], g["cy"], 2 * g["rx"], 2 * g["ry"]
    elif roi.shape == "rect":
        width, height = g["width"], g["height"]
        shape, cx, cy = "Square", g["x"] + width / 2, g["y"] + height / 2
    else:
        raise ValueError(f"Living Image export requires ellipse or rectangle ROIs. Change {roi.label or roi.id!r}.")
    roi_type = roi.roi_type or ("Background" if roi.is_background else "Measurement")
    for value in (roi_type, roi.label, roi.mouse_id):
        if any(delimiter in value for delimiter in (";", "\r", "\n")):
            raise ValueError(f"Living Image fields cannot contain semicolons or line breaks (ROI {index}).")
    scale = NATIVE_WIDTH / grid.image_width
    return (
        f"ROI {index}:\tzColorIndex=1;ROI Type={roi_type};ColorTable=BlueRedGreen;"
        f"Subject ROI=_none_;Subject ID={roi.mouse_id};Subject Label=;Bkg ROI=_none_;"
        f"LineSize=2.000000;Locked=0;PositionLocked=0;Shape={shape};"
        f"Xc={cx * scale:.12f};Yc={cy * scale:.12f};Width={width * scale:.12f};Height={height * scale:.12f};"
        f"Angle={g.get('angle_deg', 0.0):.12g};Label={roi.label};"
        f"cm per pixel={grid.fov_cm / NATIVE_WIDTH:.12f};ROIColor=255;"
    )


def _update_section(path: Path, section: str, records: list[str], *, keys: set[str] | None = None) -> None:
    content, encoding = decode_metadata_text(path.read_bytes()) if path.is_file() else ("", "utf-8")
    newline = "\r\n" if "\r\n" in content or not content else "\n"
    lines = content.splitlines()
    bounds = _section(lines, section)
    if bounds is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend([f"*** {section}:\t", *records])
    else:
        start, end = bounds
        previous = lines[start:end]
        if keys is None:
            previous = [line for line in previous if not re.match(r"\s*ROI\s+\d+\s*:", line, re.IGNORECASE)]
        else:
            previous = [line for line in previous if line.partition(":")[0].strip().casefold() not in keys]
        lines[start:end] = [*records, *previous]
    updated = newline.join(lines) + newline
    try:
        data = updated.encode(encoding)
    except UnicodeEncodeError:
        data = updated.encode("utf-8-sig")
    path.write_bytes(data)


def export_living_image_copy(
    frames: list["Frame"], rois: dict[str, ROISet], scales: dict["Channel", "DisplayLimits"], out_dir: Path,
) -> Path:
    sequences = [frame.sequence for frame in frames]
    root = ensure_output_outside_inputs(out_dir / COPY_DIRECTORY, sequences, protect_ancestors=True)
    copies = []
    for frame in frames:
        sequence = frame.sequence
        if Path(sequence.seq_id).name != sequence.seq_id or sequence.seq_id in {"", ".", ".."}:
            raise ValueError(f"Invalid Living Image copy directory name: {sequence.seq_id!r}")
        grid = rois[sequence.seq_id]
        records = [_native_roi(roi, index, grid) for index, roi in enumerate(grid.rois, 1)]
        relative = sequence.click_dir.relative_to(sequence.sequence_dir)
        copies.append((frame, relative, records))
    root.mkdir(parents=True)
    for frame, relative, records in copies:
        sequence = frame.sequence
        folder = root / sequence.seq_id
        copytree(sequence.sequence_dir, folder)
        click = folder / relative
        analyzed = find_file(click, ROI_FILE)
        if analyzed is None:
            analyzed = click / ROI_FILE
            raw = find_file(click, "ClickInfo.txt")
            if raw:
                analyzed.write_bytes(raw.read_bytes())
        _update_section(analyzed, "ROIs", records)
        scale = scales[frame.calibrated.channel]
        settings = {
            "Color Range Mode": "manualAll", "Color Table Min": f"{scale.vmin:.16g}",
            "Color Table Max": f"{scale.vmax:.16g}", "Color Table": scale.colormap,
        }
        info = find_file(folder, "SequenceInfo.txt") or folder / "SequenceInfo.txt"
        _update_section(info, "Graph Controls", [f"{key}:\t{value}" for key, value in settings.items()],
                        keys={key.casefold() for key in settings})
    return root
