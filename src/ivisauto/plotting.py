"""Render comparable IVIS overlays, QA views and group figures."""

from __future__ import annotations

import re
from collections import defaultdict
from io import BytesIO
from itertools import cycle
from math import ceil
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

import numpy as np
from matplotlib import colormaps, rc_context
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import LinearSegmentedColormap, Normalize, to_hex
from matplotlib.figure import Figure
from matplotlib.patches import Ellipse, Polygon, Rectangle
from matplotlib.ticker import ScalarFormatter
from PIL import Image

from .calibration import CalibratedImage
from .config import PlotSettings
from .io_ivis import natural_key
from .roi_schema import DisplayLimits, ROISet

if TYPE_CHECKING:
    from .pipeline import Frame


COLOR_TABLES = {
    "YellowHot": LinearSegmentedColormap.from_list("YellowHot", ("#1b0000", "#a60000", "#ff6b00", "#ffff00", "#ffffff")),
    "ReverseRainbow": LinearSegmentedColormap.from_list(
        "ReverseRainbow", ("#580088", "#2e0bd1", "#0064ff", "#00d6ca", "#4be323", "#ffff00", "#ff1800"),
    ),
    "Inferno": colormaps["inferno"],
}
PALETTE = ("#127a75", "#9852a6", "#d66b36", "#3d6db8", "#778b35", "#993c57")


def color_stops() -> dict[str, list[str]]:
    return {name: [to_hex(color) for color in table(np.linspace(0, 1, 13))]
            for name, table in COLOR_TABLES.items()}


def shared_limits(images: Iterable[CalibratedImage], settings: PlotSettings, *, rack_fraction: float = 0) -> DisplayLimits:
    samples = []
    for image in images:
        height = image.signal.shape[0]
        rack_rows = min(height - 1, ceil(height * rack_fraction))
        values = image.signal[rack_rows:].ravel()
        # A regular sample bounds memory while giving each full image representation.
        step = max(1, values.size // 8192)
        preview = values[step // 2::step]
        samples.append(preview[np.isfinite(preview)])
    values = np.concatenate(samples)
    positive = values[values > 0]
    scale_data = positive if positive.size else values
    if scale_data.size:
        low, high = np.percentile(scale_data, [settings.lower_percentile, settings.upper_percentile])
    else:
        low, high = 0.0, 1.0
    high = float(high if settings.vmax is None else settings.vmax)
    if settings.vmin is None:
        # Match Living Image auto display floor (~7% of vmax) so low-level readout noise stays transparent.
        low = float(max(low, 0.07 * high) if high > 0 else low)
    else:
        low = float(settings.vmin)
    if low >= high:
        if settings.vmax is None:
            high = low + max(abs(low) * 1e-6, 1e-12)
        else:
            low = high - max(abs(high) * 1e-6, 1e-12)
    return DisplayLimits(low, high, settings.colormap)


def _white(photograph: np.ndarray, gamma: float) -> np.ndarray:
    low, high = np.percentile(photograph, [1, 99])
    if low == high:
        low, high = float(photograph.min()), float(photograph.max())
    if low == high:
        return np.full(photograph.shape, 0.46, dtype=np.float32)
    return np.clip((photograph - low) / (high - low), 0, 1) ** gamma


def render_image(frame: Frame, display: DisplayLimits, settings: PlotSettings, view: str = "overlay") -> np.ndarray:
    signal = frame.calibrated.signal
    if view not in {"overlay", "white", "fluorescence"}:
        raise ValueError(f"Unknown image view: {view!r}")
    if view == "fluorescence":
        base = np.zeros((*signal.shape, 3), dtype=np.float32)
    else:
        base = np.repeat(_white(frame.photograph, settings.gamma)[..., None], 3, axis=2)
    if view != "white":
        visible = np.isfinite(signal) & (signal >= display.vmin)
        values = np.clip((signal[visible] - display.vmin) / (display.vmax - display.vmin), 0, 1)
        colors = COLOR_TABLES[display.colormap](values)[:, :3]
        alpha = settings.opacity if view == "overlay" else 1.0
        base[visible] = base[visible] * (1 - alpha) + colors * alpha
    return np.rint(base * 255).astype(np.uint8)


def render_png(frame: Frame, display: DisplayLimits, settings: PlotSettings, view: str) -> bytes:
    handle = BytesIO()
    Image.fromarray(render_image(frame, display, settings, view)).save(handle, format="PNG")
    return handle.getvalue()


def _figure(width: float, height: float) -> Figure:
    figure = Figure(figsize=(width, height), layout="constrained", facecolor="#ffffff")
    FigureCanvasAgg(figure)
    return figure


def _write_figure(figure: Figure, path: Path, dpi: int) -> None:
    fonts = ["Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "DejaVu Sans"]
    with rc_context({"font.sans-serif": fonts}):
        figure.savefig(path, dpi=dpi)
    figure.clear()


def _axes_image(ax, pixels: np.ndarray, rois: ROISet) -> None:
    ax.imshow(pixels, interpolation="nearest", extent=(0, pixels.shape[1], pixels.shape[0], 0))
    for roi in rois.rois:
        geometry = roi.geometry_px
        color = "#65dbff" if roi.is_background else "#91f6ba"
        style = {"edgecolor": color, "fill": False, "lw": 1.05, "linestyle": "--" if roi.is_background else "-"}
        if roi.shape == "ellipse":
            x, y = geometry["cx"], geometry["cy"]
            mark = Ellipse((x, y), 2 * geometry["rx"], 2 * geometry["ry"], angle=geometry["angle_deg"], **style)
            y -= min(geometry["ry"], geometry["rx"])
        elif roi.shape == "rect":
            x, y = geometry["x"], geometry["y"]
            mark = Rectangle((x, y), geometry["width"], geometry["height"],
                             angle=geometry.get("angle_deg", 0.0), rotation_point="center", **style)
        else:
            mark = Polygon(geometry["vertices"], closed=True, **style)
            x, y = min(geometry["vertices"], key=lambda vertex: vertex[1])
        ax.add_patch(mark)
        if roi.label:
            ax.annotate(roi.label, (x, y), xytext=(0, 3), textcoords="offset points", fontsize=7,
                        color=color, clip_on=True, ha="center", parse_math=False,
                        bbox={"facecolor": "#10191e", "alpha": 0.75, "edgecolor": "none", "pad": 1.5})
    ax.set(xlim=(0, pixels.shape[1]), ylim=(pixels.shape[0], 0))
    ax.set_axis_off()


def _colorbar(figure: Figure, axes, display: DisplayLimits, unit: str) -> None:
    from matplotlib.cm import ScalarMappable

    fmt = ScalarFormatter(useMathText=True)
    fmt.set_powerlimits((0, 0))
    figure.colorbar(
        ScalarMappable(norm=Normalize(display.vmin, display.vmax), cmap=COLOR_TABLES[display.colormap]),
        ax=axes, fraction=0.042, pad=0.025, label=unit, format=fmt,
    )


def _metric(value: float | None) -> str:
    return "—" if value is None else f"{value:.3e}"


def plot_preview(path: Path, frame: Frame, rois: ROISet, measurements: list[dict],
                 display: DisplayLimits, settings: PlotSettings) -> None:
    table_columns = min(3, max(1, (len(measurements) + 5) // 6))
    figure = _figure(10, 5 + max(1.0, len(measurements) / table_columns * 0.22))
    axes = figure.add_gridspec(2, 2, height_ratios=(4.6, max(0.8, len(measurements) / table_columns * 0.24)))
    left, right = figure.add_subplot(axes[0, 0]), figure.add_subplot(axes[0, 1])
    _axes_image(left, render_image(frame, display, settings, "white"), rois)
    _axes_image(right, render_image(frame, display, settings), rois)
    left.set_title("Photograph / ROI", loc="left", fontsize=11, fontweight="bold")
    right.set_title("Overlay / ROI", loc="left", fontsize=11, fontweight="bold")
    _colorbar(figure, right, display, frame.calibrated.unit)
    title = "   |   ".join(filter(None, (frame.sequence.seq_id, frame.sequence.labels.timepoint,
                                          frame.calibrated.quantity)))
    figure.suptitle(title, x=0.035, ha="left", fontsize=14, fontweight="bold", parse_math=False)
    table = figure.add_subplot(axes[1, :])
    table.set_axis_off()
    if measurements:
        table.text(0.012, 0.98, "ROI  /  Mean signal  /  SBR  /  Saturated pixels",
                   va="top", fontsize=8, color="#36515c", fontweight="bold")
        rows_per_column = (len(measurements) + table_columns - 1) // table_columns
        for index, row in enumerate(measurements):
            column, line = divmod(index, rows_per_column)
            label = row["label"] or row["roi_id"]
            metrics = f"{label}   {_metric(row['avg_re'])}   {_metric(row['sbr'])}   {row['saturated_pixels']}"
            table.text(0.012 + column / table_columns, 0.72 - 0.72 * line / rows_per_column,
                       metrics, va="top", fontsize=8, color="#17242c", parse_math=False)
    else:
        table.text(0.012, 0.58, "No ROIs", fontsize=9, color="#36515c")
    _write_figure(figure, path, dpi=145)


def plot_montage(path: Path, panels: list[tuple[Frame, ROISet]], display: DisplayLimits,
                 settings: PlotSettings) -> None:
    columns = min(4, len(panels))
    rows = (len(panels) + columns - 1) // columns
    figure = _figure(2.6 * columns + 1.25, 2.8 * rows + 0.45)
    axes = figure.subplots(rows, columns, squeeze=False).ravel()
    for ax, (frame, rois) in zip(axes, panels):
        _axes_image(ax, render_image(frame, display, settings), rois)
        labels = frame.sequence.labels
        title = " · ".join(filter(None, (labels.timepoint, labels.group, labels.comment1 if len(labels.comment1) <= 18 else "")))
        ax.set_title(f"{title}\n{frame.sequence.seq_id}" if title else frame.sequence.seq_id,
                     fontsize=8, loc="left", parse_math=False)
    for ax in axes[len(panels):]:
        ax.remove()
    image = panels[0][0].calibrated
    channel = " / ".join(f"{item:g} nm" for item in (image.excitation_nm, image.emission_nm) if item is not None)
    figure.suptitle(" · ".join(filter(None, (image.quantity, channel))), fontsize=12, fontweight="bold")
    _colorbar(figure, list(axes[:len(panels)]), display, image.unit)
    _write_figure(figure, path, dpi=165)


def _time_hours(label: str) -> float | None:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(min|m|h|d)?", label, flags=re.IGNORECASE)
    if not match:
        return None
    factor = {"min": 1 / 60, "m": 1 / 60, "h": 1.0, "d": 24.0}
    return float(match[1]) * factor[(match[2] or "h").lower()]


def _chart(unit: str, title: str):
    figure = _figure(7.6, 4.4)
    ax = figure.subplots()
    ax.set_title(title, loc="left", fontweight="bold", pad=14)
    ax.set_ylabel(f"Total signal ({unit})")
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", linewidth=0.65, alpha=0.28)
    ax.set_axisbelow(True)
    ax.ticklabel_format(axis="y", style="sci", scilimits=(-3, 3), useMathText=True)
    return figure, ax


def plot_timecourse(path: Path, summary: list[dict], total_unit: str) -> None:
    figure, ax = _chart(total_unit, "Signal over time")
    times = sorted({row["timepoint"] for row in summary}, key=natural_key)
    numeric = [_time_hours(time) for time in times]
    physical = all(t is not None for t in numeric)
    positions = dict(zip(times, numeric if physical else range(len(times))))
    by_group = defaultdict(list)
    for row in summary:
        if row["mean_total_re"] is not None:
            by_group[row["group"]].append(row)
    for (group, records), color in zip(by_group.items(), cycle(PALETTE)):
        records.sort(key=lambda row: positions[row["timepoint"]])
        ax.errorbar(
            [positions[row["timepoint"]] for row in records], [row["mean_total_re"] for row in records],
            yerr=[row["sd_total_re"] or 0 for row in records], label=group or "Unassigned",
            color=color, marker="o", linewidth=1.7, capsize=3,
        )
    if not physical:
        ax.set_xticks(range(len(times)), [time or "Unassigned" for time in times])
    ax.set_xlabel("Time (h)" if physical else "Time point")
    if by_group:
        ax.legend(frameon=False)
    _write_figure(figure, path, dpi=175)


def plot_organ_distribution(path: Path, observations: list[dict], total_unit: str) -> None:
    figure, ax = _chart(total_unit, "Signal by organ")
    organs = list(dict.fromkeys(row["organ"] for row in observations))
    groups = list(dict.fromkeys(row["group"] for row in observations))
    for index, (group, color) in enumerate(zip(groups, cycle(PALETTE))):
        offset = 0.72 * ((index + 0.5) / len(groups) - 0.5)
        means_x, means_y = [], []
        for x, organ in enumerate(organs):
            values = [row["total_re"] for row in observations if row["group"] == group and row["organ"] == organ
                      and row["total_re"] is not None]
            if values:
                jitter = np.linspace(-0.05, 0.05, len(values)) if len(values) > 1 else np.zeros(1)
                ax.scatter(x + offset + jitter, values, s=23, color=color, alpha=0.6)
                means_x.append(x + offset)
                means_y.append(np.mean(values))
        ax.scatter(means_x, means_y, marker="_", s=195, color=color, label=group or "Unassigned")
    ax.set_xticks(range(len(organs)), organs)
    if groups:
        ax.legend(frameon=False)
    _write_figure(figure, path, dpi=175)
