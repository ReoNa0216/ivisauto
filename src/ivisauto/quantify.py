"""Rasterize ROI geometry at pixel centres and measure calibrated signal."""

from math import cos, isclose, pi, radians, sin

import numpy as np

from .calibration import CalibratedImage
from .roi_schema import ROI, ROISet


def rasterize(roi: ROI, shape: tuple[int, int]) -> np.ndarray:
    y, x = np.ogrid[:shape[0], :shape[1]]
    y, x = y + 0.5, x + 0.5
    geometry = roi.geometry_px
    if roi.shape == "rect":
        left, top = geometry["x"], geometry["y"]
        width, height = geometry["width"], geometry["height"]
        angle = radians(geometry.get("angle_deg", 0.0))
        if angle:
            cx, cy = left + width / 2, top + height / 2
            dx, dy = x - cx, y - cy
            x, y = cx + dx * cos(angle) + dy * sin(angle), cy - dx * sin(angle) + dy * cos(angle)
        return (left <= x) & (x < left + width) & (top <= y) & (y < top + height)
    if roi.shape == "ellipse":
        angle = radians(geometry["angle_deg"])
        dx, dy = x - geometry["cx"], y - geometry["cy"]
        local_x = dx * cos(angle) + dy * sin(angle)
        local_y = -dx * sin(angle) + dy * cos(angle)
        return (local_x / geometry["rx"]) ** 2 + (local_y / geometry["ry"]) ** 2 <= 1.0 + 1e-12
    if roi.shape != "polygon":
        raise ValueError(f"Unknown ROI shape: {roi.shape!r}")
    inside = np.zeros(shape, dtype=bool)
    boundary = np.zeros(shape, dtype=bool)
    vertices = geometry["vertices"]
    for (x1, y1), (x2, y2) in zip(vertices, vertices[1:] + vertices[:1]):
        dx, dy = x2 - x1, y2 - y1
        if dx == dy == 0:
            continue
        cross = (x - x1) * dy - (y - y1) * dx
        boundary |= (
            (np.abs(cross) <= 1e-9 * max(abs(dx), abs(dy), 1.0))
            & (min(x1, x2) <= x) & (x <= max(x1, x2))
            & (min(y1, y2) <= y) & (y <= max(y1, y2))
        )
        if dy:
            inside ^= ((y1 > y) != (y2 > y)) & (x < x1 + dx * (y - y1) / dy)
    return inside | boundary


def validate_roi_grid(image: CalibratedImage, rois: ROISet) -> None:
    if rois.shape != image.signal.shape or not isclose(rois.fov_cm, image.capture.fov_cm, rel_tol=1e-8):
        raise ValueError("ROI image dimensions and FOV must match the acquisition.")


def quantify_rois(seq_id: str, image: CalibratedImage, rois: ROISet) -> list[dict]:
    validate_roi_grid(image, rois)
    pixel_area = rois.cm_per_px ** 2
    finite = np.isfinite(image.signal)
    saturated = image.lum_raw >= 0.95 * image.qc["ccd_saturation_level"]
    background = np.zeros(rois.shape, dtype=bool)
    for roi in rois.rois:
        if roi.is_background:
            background |= rasterize(roi, rois.shape)
    bg_pixels = image.signal[background]
    bg_average = float(bg_pixels.mean()) if bg_pixels.size and np.isfinite(bg_pixels).all() else None

    measurements = []
    for roi in rois.rois:
        mask = rasterize(roi, rois.shape)
        n_pixels = int(np.count_nonzero(mask))
        valid_pixels = int(np.count_nonzero(mask & finite))
        area = n_pixels * pixel_area
        pixels = image.signal[mask] if n_pixels and valid_pixels == n_pixels else None
        average = float(pixels.mean()) if pixels is not None else None
        total = None if average is None else 4 * pi * area * average
        corrected = None if average is None or bg_average is None or roi.is_background else average - bg_average
        sbr = None if corrected is None else average / max(bg_average, 1e-12)
        n_saturated = int(np.count_nonzero(mask & saturated))
        measurements.append({
            "seq_id": seq_id, "roi_id": roi.id, "shape": roi.shape, "label": roi.label,
            "mouse_id": roi.mouse_id, "group": roi.group, "organ": roi.organ, "timepoint": roi.timepoint,
            "is_background": roi.is_background, "source": roi.source, "quantity": image.quantity,
            "unit": image.unit, "total_unit": image.total_unit, "excitation_nm": image.excitation_nm,
            "emission_nm": image.emission_nm, "pixel_count": n_pixels, "valid_pixels": valid_pixels,
            "area_cm2": area, "avg_re": average, "total_re": total,
            "std_re": float(pixels.std()) if pixels is not None else None,
            "min_re": float(pixels.min()) if pixels is not None else None,
            "max_re": float(pixels.max()) if pixels is not None else None,
            "bg_avg_re": bg_average,
            "bg_subtracted_avg_re": corrected,
            "bg_subtracted_total_re": None if corrected is None else 4 * pi * area * corrected,
            "sbr": sbr, "saturated_pixels": n_saturated,
            "saturated_fraction": n_saturated / n_pixels if n_pixels else None,
            "background_overlap_pixels": 0 if roi.is_background else int(np.count_nonzero(mask & background)),
        })
    return measurements
