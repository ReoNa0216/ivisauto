"""Convert IVIS CCD counts to calibrated quantities in the signal image grid."""

import re
from dataclasses import dataclass
from math import isclose, isfinite

import numpy as np
from scipy import ndimage

from .io_ivis import CAMERA_SECTION, GRAPH_SECTION, LUM_SECTION, REFERENCE_SECTION, Sequence, read_tiff


SHELF_FOVS = {"A": 4.0, "B": 6.6, "C": 13.2, "D": 22.0}
RADIANCE_UNIT = "p/s/cm^2/sr"
EFFICIENCY_UNIT = "[p/s/cm^2/sr] / [uW/cm^2]"
NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"


@dataclass(frozen=True)
class Capture:
    fov_cm: float
    binning: int
    f_number: float
    exposure_s: float


@dataclass(frozen=True)
class CalibratedImage:
    signal: np.ndarray
    lum_raw: np.ndarray
    capture: Capture
    quantity: str
    unit: str
    total_unit: str
    excitation_nm: float | None
    emission_nm: float | None
    qc: dict

    @property
    def channel(self) -> tuple[str, float | None, float | None]:
        return self.quantity, self.excitation_nm, self.emission_nm


def _number(value: str, name: str) -> float:
    match = re.search(NUMBER, value)
    if not match or not isfinite(float(match[0])):
        raise ValueError(f"Invalid {name}: {value!r}")
    return float(match[0])


def _positive(value: str, name: str) -> float:
    number = _number(value, name)
    if number <= 0:
        raise ValueError(f"{name} must be positive.")
    return number


def _capture(section: dict[str, str]) -> Capture:
    binning = _positive(section.get("binning factor", ""), "Binning Factor")
    if not binning.is_integer():
        raise ValueError("Binning Factor must be an integer.")
    return Capture(
        _positive(section.get("field of view", ""), "Field of View"),
        int(binning),
        _positive(section.get("f number", ""), "f Number"),
        _positive(section.get("luminescent exposure (seconds)", ""), "Luminescent Exposure (Seconds)"),
    )


def _shelf(camera: dict[str, str], fov: float) -> tuple[str, float]:
    shelves = {
        shelf: _positive(
            camera.get(f"shelf position {shelf.lower()} fov", str(default)), f"Shelf Position {shelf} FOV",
        )
        for shelf, default in SHELF_FOVS.items()
    }
    shelf = min(shelves, key=lambda key: abs(shelves[key] - fov))
    return shelf, shelves[shelf]


def _coefficients(value: str, count: int, name: str) -> tuple[float, ...]:
    entries = tuple(float(part.strip()) for part in value.split(","))
    if len(entries) != count or not all(isfinite(entry) for entry in entries):
        raise ValueError(f"{name} requires {count} finite coefficients.")
    return entries


def _ccd_constant(camera: dict[str, str], capture: Capture) -> float:
    _, nominal_fov = _shelf(camera, capture.fov_cm)
    constants = {}
    for key, value in camera.items():
        match = re.fullmatch(rf"coef c-ccd at fov ({NUMBER})\s*,\s*f/?\s*({NUMBER})", key)
        if match and isclose(float(match[2]), capture.f_number, rel_tol=1e-6):
            constants[float(match[1])] = value
    for fov in (capture.fov_cm, nominal_fov):
        for key, value in constants.items():
            if isclose(key, fov, rel_tol=1e-6):
                return _positive(value, "Coef C-ccd")
    raise ValueError(f"Missing Coef C-ccd for FOV {capture.fov_cm:g}, f/{capture.f_number:g}.")


def _flat_field(camera: dict[str, str], capture: Capture, shape: tuple[int, int]) -> np.ndarray:
    shelf, _ = _shelf(camera, capture.fov_cm)
    for key, value in camera.items():
        match = re.fullmatch(rf"shelf position {shelf.lower()} ff5 f/\s*({NUMBER}) coefs", key)
        if match and isclose(float(match[1]), capture.f_number, rel_tol=1e-6):
            coefficients = _coefficients(value, 7, key)
            return flat_field(shape, capture.fov_cm, coefficients)
    raise ValueError(f"Missing Shelf Position {shelf} FF5 f/{capture.f_number:g} Coefs.")


def flat_field(shape: tuple[int, int], fov_cm: float, coefficients: tuple[float, ...]) -> np.ndarray:
    height, width = shape
    k0, k1, k2, k3, k4, x0, y0 = coefficients
    y, x = np.ogrid[:height, :width]
    cm_per_px = fov_cm / width
    radius = np.hypot(
        (x + 0.5 - width / 2) * cm_per_px - x0, (y + 0.5 - height / 2) * cm_per_px - y0,
    )
    response = (((k4 * radius + k3) * radius + k2) * radius + k1) * radius + k0
    return np.maximum(response, 0.1)


def filter_cosmic_rays(difference: np.ndarray) -> tuple[np.ndarray, int]:
    """Replace a positive local maximum only when its gap dominates local noise and structure."""
    second = ndimage.rank_filter(difference, rank=7, size=3, mode="constant", cval=-np.inf)
    third = ndimage.rank_filter(difference, rank=6, size=3, mode="constant", cval=-np.inf)
    median = ndimage.median_filter(difference, size=3, mode="reflect")
    with np.errstate(invalid="ignore"):
        minimum_gap = np.maximum.reduce((
            np.full(difference.shape, 80.0),
            8.0 * np.sqrt(np.maximum(second, 1.0)),
            2.0 * np.maximum(second - third, 0.0),
            3.0 * np.maximum(second - median, 0.0),
        ))
        hits = (difference - second > minimum_gap) & (difference - median > minimum_gap)
    return np.where(hits, median, difference), int(np.count_nonzero(hits))


def align_image(image: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """Align a co-registered full-FOV image using block means when dimensions allow."""
    if image.shape == shape:
        return image
    height, width = shape
    old_height, old_width = image.shape
    if old_height % height == old_width % width == 0:
        blocks = image.reshape(height, old_height // height, width, old_width // width)
        return blocks.mean(axis=(1, 3), dtype=np.float64)
    return ndimage.zoom(
        image.astype(np.float64), (height / old_height, width / old_width),
        order=1, mode="nearest", grid_mode=True, prefilter=False,
    )


def _filter_nm(value: str) -> float | None:
    match = re.search(NUMBER, value)
    if match:
        wavelength = float(match[0])
        if isfinite(wavelength) and wavelength > 0:
            return wavelength
    return None


def _camera_value(camera: dict[str, str], prefix: str, wavelength: float) -> str:
    for key, value in camera.items():
        match = re.fullmatch(rf"{prefix} ({NUMBER})", key)
        if match and isclose(float(match[1]), wavelength, rel_tol=1e-6):
            return value
    raise ValueError(f"Missing {prefix} {wavelength:g} in Camera System Info.")


def _radiant_efficiency(
    clean: np.ndarray, ref: np.ndarray, camera: dict[str, str], lum_capture: Capture,
    ref_capture: Capture, c_lum: float, lum_flat: np.ndarray, ex: float, em: float,
) -> tuple[np.ndarray, int]:
    excitation = _coefficients(
        _camera_value(camera, "spectral imaging excitation", ex), 4, "Spectral Imaging Excitation",
    )
    emission = _coefficients(
        _camera_value(camera, "spectral imaging filter", em), 5, "Spectral Imaging Filter",
    )
    ex_central_nm = excitation[0]
    em_transmission, em_response = emission[2:4]
    if min(ex_central_nm, em_transmission, em_response) <= 0:
        raise ValueError("Excitation central wavelength, emission transmission and response must be positive.")
    nd_factor = _positive(_camera_value(camera, "nd factor for", ex), "ND factor")
    hc_uj = 6.62607015e-34 * 2.99792458e8 / (ex_central_nm * 1e-9) * 1e6
    c_ref = _ccd_constant(camera, ref_capture)
    ref_flat = _flat_field(camera, ref_capture, clean.shape)
    factor = (
        (c_lum / c_ref) * (ref_capture.exposure_s / lum_capture.exposure_s)
        * (ref_capture.binning / lum_capture.binning) ** 2 * nd_factor / hc_uj
        / (em_transmission * em_response)
    )
    denominator = align_image(ref, clean.shape) / ref_flat
    valid = (denominator > 0) & np.isfinite(denominator)
    signal = np.divide(
        factor * (clean / lum_flat), denominator, where=valid, out=np.full(clean.shape, np.nan),
    )
    return signal, int(valid.size - np.count_nonzero(valid))


def calibrate_sequence(sequence: Sequence, calibration_scale_factor: float = 1.0) -> CalibratedImage:
    if not isfinite(calibration_scale_factor) or calibration_scale_factor <= 0:
        raise ValueError("calibration_scale_factor must be positive and finite.")
    lum_path = sequence.file("luminescent.TIF")
    if lum_path is None:
        raise ValueError(f"Missing luminescent.TIF in {sequence.click_dir}")
    lum_raw = read_tiff(lum_path)
    metadata = sequence.info.get(LUM_SECTION, {})
    camera = sequence.info.get(CAMERA_SECTION, {})
    capture = _capture(metadata)
    bias_path = sequence.file("readbiasonly.TIF")
    if bias_path is not None:
        bias = read_tiff(bias_path)
        if bias.shape != lum_raw.shape:
            raise ValueError("readbiasonly.TIF dimensions must match luminescent.TIF.")
    else:
        bias = _number(metadata.get("read bias level", ""), "Read Bias Level")
    difference = lum_raw.astype(np.float64) - np.asarray(bias, dtype=np.float64)
    clean, replaced = filter_cosmic_rays(difference)
    lum_flat = _flat_field(camera, capture, clean.shape)
    c_lum = _ccd_constant(camera, capture)
    saturation = _positive(camera.get("ccd saturation level", "61000"), "CCD Saturation Level")
    saturated = int(np.count_nonzero(lum_raw >= 0.95 * saturation))
    raw_graph_max = sequence.info.get(GRAPH_SECTION, {}).get("raw color table max", "")
    try:
        raw_graph_max = _positive(raw_graph_max, "Raw Color Table Max")
    except ValueError:
        raw_graph_max = None
    raw_peak = int(lum_raw.max())
    ex = _filter_nm(metadata.get("excitation filter", ""))
    em = _filter_nm(metadata.get("emission filter", ""))
    fluorescent = metadata.get("image subtype", "").casefold() == "fluorescent"
    reference_path = sequence.file("fluorescentreference.tif") if fluorescent else None
    invalid_reference = 0
    if reference_path is not None:
        if ex is None or em is None:
            raise ValueError("Fluorescence calibration requires numeric excitation and emission filters.")
        ref_capture = _capture(sequence.info.get(REFERENCE_SECTION, {}))
        signal, invalid_reference = _radiant_efficiency(
            clean, read_tiff(reference_path), camera, capture, ref_capture, c_lum, lum_flat, ex, em,
        )
        quantity, unit, total_unit = "Radiant Efficiency", EFFICIENCY_UNIT, "[p/s] / [uW/cm^2]"
    else:
        signal = clean * c_lum / (capture.exposure_s * capture.binning ** 2 * lum_flat)
        quantity, unit, total_unit = "Radiance", RADIANCE_UNIT, "p/s"
    signal *= calibration_scale_factor
    finite_signal = signal[np.isfinite(signal)]
    calibrated_peak = float(finite_signal.max()) if finite_signal.size else None
    qc = {
        "ccd_saturation_level": saturation, "saturated_pixels": saturated,
        "saturated_fraction": saturated / lum_raw.size, "cosmic_replaced_pixels": replaced,
        "read_bias_source": "image" if bias_path else "metadata",
        "raw_peak": raw_peak, "calibrated_peak": calibrated_peak, "raw_color_table_max": raw_graph_max,
        "raw_color_table_max_ratio": (
            calibrated_peak / raw_graph_max if calibrated_peak is not None and raw_graph_max else None
        ),
        "invalid_reference_pixels": invalid_reference,
        "missing_fluorescent_reference": fluorescent and reference_path is None,
        "calibration_scale_factor": calibration_scale_factor,
    }
    return CalibratedImage(signal, lum_raw, capture, quantity, unit, total_unit, ex, em, qc)
