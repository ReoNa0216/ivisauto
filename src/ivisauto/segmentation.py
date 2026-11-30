"""Propose reviewable subject, organ and dark-background ROIs."""

from dataclasses import dataclass, replace
from math import ceil

import numpy as np
from scipy import ndimage

from .calibration import align_image
from .config import AssayConfig
from .io_ivis import Labels
from .quantify import rasterize
from .roi_schema import ROI


@dataclass(frozen=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int
    pixels: int = 0

    @property
    def x(self) -> float:
        return (self.left + self.right) / 2

    @property
    def y(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


def _contrast_mask(feature: np.ndarray, allowed: np.ndarray, *, peak_percentile: float = 98.5,
                   rel_weight: float = 0.14, sigma_weight: float = 3.5) -> np.ndarray:
    sample = feature[allowed & np.isfinite(feature)]
    if not sample.size:
        return np.zeros_like(allowed)
    middle = np.median(sample)
    noise = 1.4826 * np.median(np.abs(sample - middle))
    peak = np.percentile(sample, peak_percentile)
    if peak <= middle:
        peak = sample.max()
    threshold = middle + max(sigma_weight * noise, rel_weight * (peak - middle))
    return allowed & (feature > threshold)


def _foreground(photo: np.ndarray, signal: np.ndarray, allowed: np.ndarray, minimum: int,
                *, dark_tissue: bool = False) -> tuple[np.ndarray, list[Box]]:
    height, width = photo.shape
    border = max(1, width // 16)
    side = ndimage.gaussian_filter1d(np.median(photo[:, :border], axis=1), max(1.0, height / 35))
    other = ndimage.gaussian_filter1d(np.median(photo[:, -border:], axis=1), max(1.0, height / 35))
    weight = np.linspace(0, 1, width)
    platform = side[:, None] * (1 - weight) + other[:, None] * weight
    scale = max(1.5, min(photo.shape) / 30)
    local_bg = ndimage.gaussian_filter(photo, scale)
    contrast = np.maximum(np.abs(photo - platform), np.abs(photo - local_bg))
    photo_mask = _contrast_mask(contrast, allowed)
    if dark_tissue:
        # Unstained ex vivo organs on bright matte paper are darker than both local and global paper levels.
        paper_median = float(np.median(photo[allowed]))
        wide_bg = np.minimum(ndimage.gaussian_filter(photo, max(4.0, min(photo.shape) / 10)), paper_median)
        dark_drop = np.maximum(wide_bg - photo, 0.0)
        if np.percentile(dark_drop[allowed], 99.0) > 0:
            photo_mask |= _contrast_mask(dark_drop, allowed, peak_percentile=97.0, rel_weight=0.22, sigma_weight=3.2)
    valid_signal = signal[allowed & np.isfinite(signal)]
    baseline = np.median(valid_signal) if valid_signal.size else 0.0
    smooth = ndimage.gaussian_filter(np.where(allowed & np.isfinite(signal), signal, baseline), 0.65)
    mask = photo_mask | _contrast_mask(smooth, allowed)
    if min(mask.shape) >= 8:
        mask = ndimage.binary_opening(mask)
        mask = ndimage.binary_closing(mask, iterations=max(1, min(mask.shape) // 200))
        mask = ndimage.binary_fill_holes(mask) & allowed
    labeled, count = ndimage.label(mask, structure=np.ones((3, 3)))
    areas = np.bincount(labeled.ravel(), minlength=count + 1)
    kept = areas >= minimum
    kept[0] = False
    boxes = [
        Box(xs.start, ys.start, xs.stop, ys.stop, int(areas[index]))
        for index, (ys, xs) in enumerate(ndimage.find_objects(labeled), 1)
        if kept[index]
    ]
    return kept[labeled], sorted(boxes, key=lambda box: box.pixels, reverse=True)


def _mask_box(mask: np.ndarray, left: int = 0, top: int = 0) -> Box | None:
    y, x = np.nonzero(mask)
    if not x.size:
        return None
    return Box(int(x.min()) + left, int(y.min()) + top, int(x.max()) + left + 1,
               int(y.max()) + top + 1, x.size)


def _ellipse(box: Box, index: int, labels: Labels, *, mouse: str = "", group: str = "", organ: str = "",
             approximate: bool = False) -> ROI:
    label_parts = [part for part in (organ, group if organ and mouse else "", mouse) if part]
    if not label_parts:
        label_parts = [f"ROI {index}"]
    return ROI(
        f"roi-{index}", "ellipse",
        {"cx": box.x, "cy": box.y, "rx": max(0.5, 0.54 * box.width),
         "ry": max(0.5, 0.54 * box.height), "angle_deg": 0.0},
        label=" ".join(label_parts), mouse_id=mouse, group=group, organ=organ, timepoint=labels.timepoint,
        source="auto_approximate" if approximate else "auto",
    )


def _slots(mask: np.ndarray, count: int, rack: int) -> list[tuple[Box, bool]]:
    height, width = mask.shape
    bounds = _mask_box(mask)
    left, right = (bounds.left, bounds.right) if bounds and bounds.width >= 0.65 * width else (0, width)
    if count > right - left:
        raise ValueError("There are more mouse slots than image columns.")
    edges = np.linspace(left, right, count + 1).round().astype(int)
    projection = ndimage.gaussian_filter1d(mask.sum(axis=0).astype(float), max(0.8, width / 140))
    radius = round((right - left) / count * 0.22)
    for index in range(1, count):
        target = edges[index]
        candidates = np.arange(max(edges[index - 1] + 1, target - radius),
                               min(edges[index + 1] - 1, target + radius) + 1)
        if candidates.size:
            penalty = np.abs(candidates - target) / max(radius, 1) * max(1, projection.max()) * 0.12
            edges[index] = candidates[np.argmin(projection[candidates] + penalty)]
    slots = []
    for start, stop in zip(edges[:-1], edges[1:]):
        bounds = _mask_box(mask[:, start:stop], int(start))
        if bounds is None:
            margin = (stop - start) // 5
            margin_y = (height - rack) // 4
            bounds = Box(int(start + margin), rack + margin_y, int(stop - margin), height - margin_y)
            slots.append((bounds, True))
        else:
            slots.append((bounds, False))
    return slots


def _trim_mouse_tail(mask: np.ndarray, box: Box) -> Box:
    """Trim a long thin mouse tail below the torso while leaving compact oval bodies intact."""
    if box.height < 20 or box.width < 8:
        return box
    sub = mask[box.top:box.bottom, box.left:box.right]
    row_widths = sub.sum(axis=1)
    nonzero = row_widths[row_widths > 0]
    if nonzero.size < 10:
        return box
    torso_width = float(np.percentile(nonzero, 88))
    wide_rows = np.flatnonzero(row_widths >= 0.36 * torso_width)
    if not wide_rows.size:
        return box
    new_rel_bottom = int(wide_rows[-1]) + 1
    trimmed = box.height - new_rel_bottom
    if trimmed >= max(6, int(0.14 * box.height)):
        trimmed_box = _mask_box(sub[:new_rel_bottom], box.left, box.top)
        if trimmed_box is not None and trimmed_box.height >= 8:
            return trimmed_box
    return box


def _live_rois(mask: np.ndarray, boxes: list[Box], labels: Labels, cfg: AssayConfig,
               rack: int, notes: list[str]) -> list[ROI]:
    # Fragments such as tails and isolated reflections are smaller than the body proposal.
    if boxes:
        boxes = [box for box in boxes if box.pixels >= boxes[0].pixels * 0.14]
    count = len(labels.mouse_ids) or cfg.segmentation.mouse_slots
    if count and len(boxes) != count:
        notes.append(f"mouse_count_mismatch: detected {len(boxes)}, expected {count}")
    if count and len(boxes) < count:
        slots = _slots(mask, count, rack)
    else:
        slots = [(box, False) for box in sorted(boxes[:count], key=lambda item: item.x)]
    if not labels.mouse_ids:
        notes.append("missing_mouse_ids: confirm the left-to-right subject labels")
    if "," in labels.group or "/" in labels.group:
        notes.append("mouse_group_ambiguous: confirm each mouse's group in the editor")
    rois = []
    for index, (box, approximate) in enumerate(slots, 1):
        if not approximate:
            box = _trim_mouse_tail(mask, box)
        mouse = labels.mouse_ids[index - 1] if index <= len(labels.mouse_ids) else ""
        roi = _ellipse(box, index, labels, mouse=mouse, group=labels.group, approximate=approximate)
        rois.append(roi)
    if cfg.segmentation.uniform_roi_size and len(rois) > 1:
        measured = [roi.geometry_px for roi in rois if roi.source == "auto"]
        sizes = measured or [roi.geometry_px for roi in rois]
        rx, ry = np.percentile([(g["rx"], g["ry"]) for g in sizes], 75, axis=0)
        ry = min(ry, *(roi.geometry_px["cy"] - rack for roi in rois))
        return [replace(roi, geometry_px={**roi.geometry_px, "rx": float(rx), "ry": float(ry)}) for roi in rois]
    for index, roi in enumerate(rois):
        # The rack exclusion applies to the full ellipse, including its padding.
        geometry = roi.geometry_px
        if geometry["cy"] - geometry["ry"] < rack:
            rois[index] = replace(roi, geometry_px={**geometry, "ry": geometry["cy"] - rack})
    return rois


def _organ_rows(boxes: list[Box], labels: Labels, orders: tuple[tuple[str, ...], ...],
                shape: tuple[int, int], notes: list[str]) -> list[ROI]:
    counts = [len(row) for row in orders]
    expected = sum(counts)
    if len(boxes) != expected:
        notes.append(f"organ_count_mismatch: detected {len(boxes)}, expected {expected}")
    boxes = sorted(boxes[:expected], key=lambda item: item.y)
    # Use the layer boundary visible in the photograph; the expected row sizes break close ties.
    if len(boxes) >= 2:
        gaps = np.diff([box.y for box in boxes]) - (
            0.08 * shape[0] * np.abs(np.arange(1, len(boxes)) - counts[0])
        )
        cut = int(np.argmax(gaps)) + 1
        if boxes[cut].y - boxes[cut - 1].y < 0.56 * np.median([box.height for box in boxes]):
            cut = sum(box.y < shape[0] / 2 for box in boxes)
    else:
        cut = sum(box.y < shape[0] / 2 for box in boxes)
    mouse = labels.mouse_ids[0] if len(labels.mouse_ids) == 1 else ""
    if not mouse:
        notes.append("missing_mouse_id: confirm the single mouse ID")
    rois = []
    for row, (row_boxes, names) in enumerate(zip((boxes[:cut], boxes[cut:]), orders), 1):
        if len(row_boxes) != len(names):
            notes.append(f"organ_row_count_mismatch: row {row} has {len(row_boxes)}, expected {len(names)}")
        for column, box in enumerate(sorted(row_boxes, key=lambda item: item.x)):
            organ = names[column] if len(row_boxes) == len(names) else ""
            rois.append(_ellipse(box, len(rois) + 1, labels, mouse=mouse, organ=organ, group=labels.group))
    return rois


def _organ_columns(boxes: list[Box], labels: Labels, notes: list[str]) -> list[ROI]:
    columns = labels.cohort_columns
    if not columns:
        notes.append("missing_cohort_labels: enter group and mouse IDs for the detected organ ROIs")
        return [_ellipse(box, index, labels, organ=labels.organ) for index, box in enumerate(
            sorted(boxes, key=lambda box: (box.x, box.y)), 1,
        )]
    expected = sum(len(ids) for _, ids in columns)
    if len(boxes) != expected:
        notes.append(f"cohort_count_mismatch: detected {len(boxes)}, expected {expected}")
    boxes = sorted(boxes[:expected], key=lambda box: box.x)
    gaps = np.diff([box.x for box in boxes])
    separation = 0.45 * np.median([box.width for box in boxes]) if boxes else 0
    cuts = sorted(
        cut + 1 for cut in np.argsort(-gaps, kind="stable")[:len(columns) - 1] if gaps[cut] > separation
    )
    grid = [boxes[left:right] for left, right in zip([0, *cuts], [*cuts, len(boxes)])]
    # If a whole column may be missing, assigning remaining columns by ordinal could change groups.
    if len(grid) != len(columns):
        notes.append("cohort_columns_unresolved: assign group and mouse IDs in the editor")
        return [_ellipse(box, index, labels, organ=labels.organ) for index, box in enumerate(boxes, 1)]
    rois = []
    for (group, mice), column in zip(columns, grid):
        if len(column) != len(mice):
            notes.append(f"cohort_column_count_mismatch: {group} has {len(column)}, expected {len(mice)}")
        for row, box in enumerate(sorted(column, key=lambda item: item.y)):
            mouse = mice[row] if len(column) == len(mice) else ""
            rois.append(_ellipse(box, len(rois) + 1, labels, mouse=mouse, group=group, organ=labels.organ))
    return rois


def _background(signal: np.ndarray, allowed: np.ndarray, foreground: np.ndarray, rois: list[ROI],
                labels: Labels, notes: list[str]) -> ROI:
    excluded = foreground.copy()
    for roi in rois:
        excluded |= rasterize(roi, signal.shape)
    valid = allowed & np.isfinite(signal)
    short_side = min(signal.shape)
    radius = min((short_side - 1) // 2, max(1, round(short_side * 0.038)))
    for size in dict.fromkeys((2 * radius + 1, 1)):
        free = ndimage.minimum_filter(valid & ~excluded, size=size, mode="constant", cval=0)
        if free.any():
            break
    else:
        size = 1
        free = valid if valid.any() else allowed
        notes.append("background_overlap: no clear dark window, move the background ROI")
    if size == 1 and radius:
        notes.append("small_background_roi: confirm an adequately sized dark region")
    pooled = ndimage.uniform_filter(np.where(valid, signal, 0.0), size=size)
    y, x = np.unravel_index(np.argmin(np.where(free, pooled, np.inf)), signal.shape)
    return ROI(
        "background", "rect", {"x": int(x - size // 2), "y": int(y - size // 2), "width": size, "height": size},
        label="Background", timepoint=labels.timepoint, is_background=True, source="auto",
    )


def propose_rois(photo: np.ndarray, signal: np.ndarray, labels: Labels, config: AssayConfig) -> tuple[tuple[ROI, ...], list[str]]:
    photo = align_image(photo, signal.shape).astype(np.float32, copy=False)
    rack = 0
    if config.mode in {"in_vivo_multi_mouse", "ex_vivo_organ_cohort_grid"} and config.segmentation.rack_fraction > 0:
        rack = min(signal.shape[0] - 1, ceil(signal.shape[0] * config.segmentation.rack_fraction))
    allowed = np.ones(signal.shape, dtype=bool)
    allowed[:rack] = False
    if config.mode != "in_vivo_multi_mouse" and min(signal.shape) >= 160:
        # Exclude torn background-paper edge at the bottom/sides on real ex vivo acquisitions.
        side_edge = max(2, round(min(signal.shape) * (0.10 if config.mode == "ex_vivo_organ_cohort_grid" else 0.04)))
        bottom_edge = max(2, round(signal.shape[0] * (0.14 if config.mode == "ex_vivo_organ_cohort_grid" else 0.06)))
        allowed[-bottom_edge:, :] = False
        allowed[:, :side_edge] = False
        allowed[:, -side_edge:] = False
        if config.mode == "ex_vivo_organ_cohort_grid":
            allowed[:max(rack, round(signal.shape[0] * 0.24)), :] = False
    minimum = max(4, ceil(signal.size * config.segmentation.min_area_fraction))
    mask, boxes = _foreground(
        photo, signal, allowed, minimum, dark_tissue=(config.mode == "ex_vivo_organ_cohort_grid"),
    )
    notes = [] if boxes else ["no_foreground: inspect the photograph and add signal ROIs where needed"]
    if config.mode == "in_vivo_multi_mouse":
        rois = _live_rois(mask, boxes, labels, config, rack, notes)
    elif config.mode == "ex_vivo_single_mouse_organs":
        rois = _organ_rows(boxes, labels, config.segmentation.organ_rows, signal.shape, notes)
    else:
        rois = _organ_columns(boxes, labels, notes)
    if config.segmentation.include_background_roi:
        rois.append(_background(signal, allowed, mask, rois, labels, notes))
    return tuple(rois), notes
