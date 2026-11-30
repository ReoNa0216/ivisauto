"""Read assay presets and validate the settings shared by CLI and editor."""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from sysconfig import get_path

import yaml


ASSAYS = {
    "in_vivo_fluorescence_dir": "in_vivo_multi_mouse",
    "ex_vivo_single_mouse_organs": "ex_vivo_single_mouse_organs",
    "ex_vivo_organ_cohort_grid": "ex_vivo_organ_cohort_grid",
}
COLORMAPS = ("YellowHot", "ReverseRainbow", "Inferno")


@dataclass(frozen=True)
class SegmentationSettings:
    rack_fraction: float = 0.22
    min_area_fraction: float = 0.001
    mouse_slots: int | None = None
    organ_rows: tuple[tuple[str, ...], ...] = (("Heart", "Lung", "Liver"), ("Spleen", "Kidney"))
    uniform_roi_size: bool = True
    include_background_roi: bool = True


@dataclass(frozen=True)
class PlotSettings:
    colormap: str = "YellowHot"
    vmin: float | None = None
    vmax: float | None = None
    lower_percentile: float = 70.0
    upper_percentile: float = 99.5
    gamma: float = 0.85
    opacity: float = 0.82


@dataclass(frozen=True)
class AssayConfig:
    assay: str
    mode: str
    calibration_scale_factor: float = 1.0
    segmentation: SegmentationSettings = SegmentationSettings()
    plotting: PlotSettings = PlotSettings()


def preset_path(name: str) -> Path:
    if name not in ASSAYS:
        raise ValueError(f"Unknown preset {name!r}. Choose from {', '.join(ASSAYS)}.")
    filename = f"{name}.yaml"
    local = Path(__file__).resolve().parents[2] / "configs" / "presets" / filename
    if local.is_file():
        return local
    return Path(get_path("data")) / "share" / "ivisauto" / "presets" / filename


def _number(value: object, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number.")
    return float(value)


def _options(value: object, name: str, allowed: set[str]) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a mapping.")
    unknown = value.keys() - allowed
    if unknown:
        raise ValueError(f"Unknown keys in {name}: {', '.join(sorted(map(str, unknown)))}")
    return value


def load_config(path: Path) -> AssayConfig:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    fields = _options(raw, str(path), {
        "assay", "mode", "calibration_scale_factor", "segmentation", "plotting",
    })
    assay = fields.get("assay", path.stem)
    mode = fields.get("mode")
    if not isinstance(assay, str) or not assay.strip():
        raise ValueError("assay must be a nonempty string.")
    if mode not in ASSAYS.values():
        raise ValueError(f"Unknown segmentation mode: {mode!r}")
    scale = _number(fields.get("calibration_scale_factor", 1.0), "calibration_scale_factor")
    if scale <= 0:
        raise ValueError("calibration_scale_factor must be positive.")

    segmentation = _options(fields.get("segmentation", {}), "segmentation", {
        "rack_fraction", "min_area_fraction", "mouse_slots", "organ_rows", "uniform_roi_size",
        "include_background_roi",
    }).copy()
    defaults = SegmentationSettings()
    for key in ("uniform_roi_size", "include_background_roi"):
        if key in segmentation and type(segmentation[key]) is not bool:
            raise ValueError(f"{key} must be true or false.")
    for key in ("rack_fraction", "min_area_fraction"):
        segmentation[key] = _number(segmentation.get(key, getattr(defaults, key)), key)
    if not 0 <= segmentation["rack_fraction"] < 0.8:
        raise ValueError("rack_fraction must be in [0, 0.8).")
    if not 0 < segmentation["min_area_fraction"] < 1:
        raise ValueError("min_area_fraction must be in (0, 1).")
    slots = segmentation.get("mouse_slots")
    if slots is not None and (type(slots) is not int or slots < 1):
        raise ValueError("mouse_slots must be a positive integer.")
    if "organ_rows" in segmentation:
        rows = segmentation["organ_rows"]
        if not isinstance(rows, list) or len(rows) != 2 or any(
            not isinstance(row, list) or not row or any(
                not isinstance(name, str) or not name.strip() for name in row
            ) for row in rows
        ):
            raise ValueError("organ_rows must contain two nonempty lists of organ names.")
        segmentation["organ_rows"] = tuple(tuple(row) for row in rows)

    plot = _options(fields.get("plotting", {}), "plotting", {
        "colormap", "vmin", "vmax", "lower_percentile", "upper_percentile", "gamma", "opacity",
    }).copy()
    for key, value in plot.items():
        if key != "colormap" and (value is not None or key not in {"vmin", "vmax"}):
            plot[key] = _number(value, key)
    plotting = PlotSettings(**plot)
    if plotting.colormap not in COLORMAPS:
        raise ValueError(f"Unknown color table: {plotting.colormap!r}")
    if not 0 <= plotting.lower_percentile < plotting.upper_percentile <= 100:
        raise ValueError("Plot percentiles must increase within [0, 100].")
    if plotting.gamma <= 0 or not 0 <= plotting.opacity <= 1:
        raise ValueError("Plot gamma must be positive and opacity must be in [0, 1].")
    if plotting.vmin is not None and plotting.vmax is not None and plotting.vmin >= plotting.vmax:
        raise ValueError("Plot vmax must exceed vmin.")
    return AssayConfig(assay, mode, scale, SegmentationSettings(**segmentation), plotting)
