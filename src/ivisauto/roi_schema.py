"""Version 1 ROI documents with image-edge pixel coordinates and derived centimetres."""

import json
from dataclasses import dataclass, fields
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

from .config import COLORMAPS


VERSION = 1


def _finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number.")
    return float(value)


def _geometry(shape: str, data: object) -> dict:
    if not isinstance(data, dict):
        raise ValueError("geometry_px must be an object.")
    if shape == "polygon":
        vertices = data.get("vertices")
        if not isinstance(vertices, list) or len(vertices) < 3:
            raise ValueError("A polygon requires at least three vertices.")
        if any(not isinstance(vertex, list) or len(vertex) != 2 for vertex in vertices):
            raise ValueError("Each polygon vertex must contain x and y.")
        points = [[_finite(x, "x"), _finite(y, "y")] for x, y in vertices]
        twice_area = sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1]))
        if abs(twice_area) < 1e-8:
            raise ValueError("A polygon requires a nonzero area.")
        return {"vertices": points}
    if shape == "rect":
        names = ("x", "y", "width", "height")
        sizes = ("width", "height")
    elif shape == "ellipse":
        names = ("cx", "cy", "rx", "ry", "angle_deg")
        sizes = ("rx", "ry")
    else:
        raise ValueError(f"Unknown ROI shape: {shape!r}")
    if not all(name in data for name in names):
        raise ValueError(f"{shape} requires {', '.join(names)}.")
    geometry = {name: _finite(data[name], name) for name in names}
    if shape == "rect" and "angle_deg" in data:
        geometry["angle_deg"] = _finite(data["angle_deg"], "angle_deg")
    if any(geometry[name] <= 0 for name in sizes):
        raise ValueError(f"{shape} dimensions must be positive.")
    return geometry


@dataclass(frozen=True)
class ROI:
    id: str
    shape: str
    geometry_px: dict
    label: str = ""
    mouse_id: str = ""
    group: str = ""
    organ: str = ""
    timepoint: str = ""
    is_background: bool = False
    source: str = "manual"
    roi_type: str = ""

    @classmethod
    def from_dict(cls, data: object) -> "ROI":
        if not isinstance(data, dict):
            raise ValueError("Each ROI must be an object.")
        if not isinstance(data.get("id"), str) or not data["id"].strip():
            raise ValueError("Each ROI requires a nonempty string id.")
        geometry = _geometry(data.get("shape"), data.get("geometry_px"))
        values = {key: data[key] for key in (field.name for field in fields(cls)) if key in data}
        values["geometry_px"] = geometry
        for key in ("label", "mouse_id", "group", "organ", "timepoint", "source", "roi_type"):
            if key in values and not isinstance(values[key], str):
                raise ValueError(f"ROI {key} must be a string.")
        if "is_background" in values and not isinstance(values["is_background"], bool):
            raise ValueError("ROI is_background must be true or false.")
        return cls(**values)

    def to_dict(self, image: "ROISet") -> dict:
        geometry = self.geometry_px
        scale = image.cm_per_px
        offset_x, offset_y = image.image_width / 2, image.image_height / 2
        if self.shape == "polygon":
            cm = {"vertices": [[(x - offset_x) * scale, (y - offset_y) * scale]
                               for x, y in geometry["vertices"]]}
        elif self.shape == "ellipse":
            cm = {
                "cx": (geometry["cx"] - offset_x) * scale, "cy": (geometry["cy"] - offset_y) * scale,
                "rx": geometry["rx"] * scale, "ry": geometry["ry"] * scale,
                "angle_deg": geometry["angle_deg"],
            }
        else:
            cm = {
                "x": (geometry["x"] - offset_x) * scale, "y": (geometry["y"] - offset_y) * scale,
                "width": geometry["width"] * scale, "height": geometry["height"] * scale,
            }
            if "angle_deg" in geometry:
                cm["angle_deg"] = geometry["angle_deg"]
        return {**vars(self), "geometry_cm": cm}


def parse_roi_list(data: object) -> tuple[ROI, ...]:
    if not isinstance(data, list):
        raise ValueError("rois must be an array.")
    rois = tuple(ROI.from_dict(item) for item in data)
    if len({roi.id for roi in rois}) != len(rois):
        raise ValueError("ROI IDs must be unique within each sequence.")
    return rois


@dataclass(frozen=True)
class DisplayLimits:
    vmin: float
    vmax: float
    colormap: str

    @classmethod
    def from_dict(cls, data: object) -> "DisplayLimits":
        if not isinstance(data, dict):
            raise ValueError("Display limits must be an object.")
        vmin = _finite(data.get("vmin"), "vmin")
        vmax = _finite(data.get("vmax"), "vmax")
        colormap = data.get("colormap")
        if vmin >= vmax or colormap not in COLORMAPS:
            raise ValueError("Display limits require vmin < vmax and a known color table.")
        return cls(vmin, vmax, colormap)


@dataclass(frozen=True)
class ROISet:
    image_width: int
    image_height: int
    fov_cm: float
    rois: tuple[ROI, ...]
    display: DisplayLimits | None = None

    @property
    def cm_per_px(self) -> float:
        return self.fov_cm / self.image_width

    @property
    def shape(self) -> tuple[int, int]:
        return self.image_height, self.image_width

    @classmethod
    def from_dict(cls, data: object) -> "ROISet":
        if not isinstance(data, dict):
            raise ValueError("Each sequence must be an object.")
        width, height = data.get("image_width"), data.get("image_height")
        if any(type(size) is not int or size < 1 for size in (width, height)):
            raise ValueError("Image width and height must be positive integers.")
        fov = _finite(data.get("fov_cm"), "fov_cm")
        if fov <= 0:
            raise ValueError("fov_cm must be positive.")
        display = DisplayLimits.from_dict(data["display"]) if "display" in data else None
        return cls(width, height, fov, parse_roi_list(data.get("rois")), display)


def encode_rois(sequences: dict[str, ROISet]) -> dict:
    return {"version": VERSION, "sequences": {
        seq_id: {
            "image_width": image.image_width, "image_height": image.image_height, "fov_cm": image.fov_cm,
            "cm_per_px": image.cm_per_px, "rois": [roi.to_dict(image) for roi in image.rois],
            **({"display": vars(image.display)} if image.display is not None else {}),
        } for seq_id, image in sequences.items()
    }}


def decode_rois(data: object) -> dict[str, ROISet]:
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != VERSION:
        raise ValueError(f"Expected ROI document version {VERSION}.")
    sequences = data.get("sequences")
    if not isinstance(sequences, dict) or not sequences or any(
        not isinstance(seq_id, str) or not seq_id.strip() for seq_id in sequences
    ):
        raise ValueError("ROI document requires a nonempty sequences object with sequence IDs.")
    return {seq_id: ROISet.from_dict(item) for seq_id, item in sequences.items()}


def load_rois(path: Path) -> dict[str, ROISet]:
    return decode_rois(json.loads(path.read_text(encoding="utf-8-sig")))


def write_json(path: Path, value: object) -> None:
    """Publish complete JSON even if serialization or replacement fails."""
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, prefix=f".{path.name}-", delete=False,
    ) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle, indent=2, ensure_ascii=False, allow_nan=False)
            handle.write("\n")
            handle.close()
            temporary.replace(path)
        finally:
            handle.close()
            temporary.unlink(missing_ok=True)


def save_rois(path: Path, sequences: dict[str, ROISet]) -> None:
    write_json(path, encode_rois(sequences))
