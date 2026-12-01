"""Write IVIS measurement tables, quality notes and a machine-readable audit."""

import csv
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from statistics import mean, stdev

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .calibration import CalibratedImage
from .io_ivis import GRAPH_SECTION, LUM_SECTION, Sequence
from .roi_schema import ROISet, save_rois, write_json


METADATA_FIELDS = (
    "seq_id", "sequence_dir", "click_dir", "sequence_png", "user", "experiment", "group",
    "comment1", "comment2", "timepoint", "mouse_ids", "cohort_columns", "organ", "is_repeat",
    "repeat_note", "acquisition_date", "acquisition_time", "probe", "subject_size", "subtype",
    "fov_cm", "binning", "f_number", "exposure_s", "image_width", "image_height",
    "excitation_nm", "emission_nm", "quantity", "unit", "color_table", "color_table_min", "color_table_max",
    "raw_color_table_min", "raw_color_table_max", "intensity_calibration", "background", "cosmic", "flat_field",
    "ccd_saturation_level", "saturated_pixels", "saturated_fraction", "cosmic_replaced_pixels",
    "read_bias_source", "raw_peak", "raw_color_table_max_ratio", "invalid_reference_pixels",
    "missing_fluorescent_reference", "calibration_scale_factor",
)
MEASUREMENT_FIELDS = (
    "seq_id", "roi_id", "shape", "label", "mouse_id", "group", "organ", "timepoint",
    "is_background", "source", "quantity", "unit", "total_unit", "excitation_nm", "emission_nm",
    "pixel_count", "valid_pixels", "area_cm2", "avg_re", "total_re", "std_re", "min_re", "max_re",
    "bg_avg_re", "bg_subtracted_avg_re",
    "bg_subtracted_total_re", "sbr", "saturated_pixels", "saturated_fraction", "background_overlap_pixels",
)
SUMMARY_METRICS = (
    "n_animals", "n_valid", "n_background_corrected", "mean_avg_re", "mean_total_re", "sd_total_re",
    "mean_bg_subtracted_avg_re", "mean_bg_subtracted_total_re",
)
CHANNEL_FIELDS = ("quantity", "unit", "total_unit", "excitation_nm", "emission_nm")
QA_FIELDS = ("seq_id", "roi_id", "severity", "code", "detail")


def sequence_metadata(sequence: Sequence, image: CalibratedImage) -> dict:
    labels = asdict(sequence.labels)
    lum = sequence.info.get(LUM_SECTION, {})
    graph = sequence.info.get(GRAPH_SECTION, {})
    return {
        "seq_id": sequence.seq_id, "sequence_dir": str(sequence.sequence_dir),
        "click_dir": str(sequence.click_dir), "sequence_png": str(sequence.sequence_png) if sequence.sequence_png else None,
        **labels, **asdict(image.capture),
        "acquisition_date": lum.get("acquisition date"), "acquisition_time": lum.get("acquisition time"),
        "probe": lum.get("probe"), "subject_size": lum.get("subject size"), "subtype": lum.get("image subtype"),
        "image_width": image.signal.shape[1], "image_height": image.signal.shape[0],
        "excitation_nm": image.excitation_nm, "emission_nm": image.emission_nm,
        "quantity": image.quantity, "unit": image.unit,
        **{key.replace(" ", "_"): graph.get(key) for key in (
            "color table", "color table min", "color table max", "raw color table min",
            "intensity calibration", "background", "cosmic", "flat field",
        )}, **image.qc,
    }


def qa_notes(sequence: Sequence, image: CalibratedImage, rows: list[dict],
             segmentation_notes: list[str], *, check_rois: bool = True) -> list[dict]:
    notes = []

    def add(code: str, detail: str, severity: str = "review", roi_id: str = "") -> None:
        notes.append({
            "seq_id": sequence.seq_id, "roi_id": roi_id, "severity": severity, "code": code, "detail": detail,
        })

    qc = image.qc
    if sequence.labels.is_repeat:
        add("repeat_shot", f"{sequence.labels.repeat_note or 'Repeat'}; excluded from group/organ summaries.")
    if qc["saturated_pixels"]:
        add("image_saturation", f"{qc['saturated_pixels']} raw pixels at or above 95% of the CCD threshold.")
    if qc["cosmic_replaced_pixels"]:
        add("cosmic_rays", f"{qc['cosmic_replaced_pixels']} isolated pulses replaced by local medians.", "info")
    if qc["read_bias_source"] == "metadata":
        add("scalar_read_bias", "Read Bias Level from metadata was applied.", "info")
    if qc["missing_fluorescent_reference"]:
        add("missing_fluorescent_reference", "Fluorescent reference is missing; results use Radiance units.")
    if qc["invalid_reference_pixels"]:
        add("invalid_reference", f"{qc['invalid_reference_pixels']} pixels have a nonpositive or invalid reference.")
    if qc["raw_color_table_max_ratio"] is not None and qc["raw_color_table_max_ratio"] > 1.15:
        add("calibration_peak_offset", f"Calibrated peak / Raw Color Table Max = {qc['raw_color_table_max_ratio']:.3g}.", "info")
    for note in segmentation_notes:
        code, _, detail = note.partition(":")
        add(code, detail.strip())
    if check_rois:
        backgrounds = [row for row in rows if row["is_background"]]
        if not backgrounds:
            add("missing_valid_background", "No background ROI; background correction is blank.", "info")
        elif not any(row["avg_re"] is not None for row in backgrounds):
            add("missing_valid_background", "Provide a background ROI with valid signal pixels for correction.")
    if check_rois and not any(not row["is_background"] for row in rows):
        add("no_signal_rois", "Add or review specimen ROIs for this acquisition.")
    for row in rows:
        roi_id = row["roi_id"]
        if not row["pixel_count"]:
            add("empty_roi", "ROI contains no image pixel centres.", roi_id=roi_id)
        elif row["valid_pixels"] < row["pixel_count"]:
            add("invalid_roi_signal", "Some ROI pixels lack a valid calibration.", roi_id=roi_id)
        if row["saturated_pixels"]:
            add("roi_saturation", f"{row['saturated_pixels']} saturated pixels in ROI.", roi_id=roi_id)
        if row["background_overlap_pixels"]:
            add("background_overlap", f"{row['background_overlap_pixels']} ROI pixels also belong to the background.",
                roi_id=roi_id)
    return notes


def biological_observations(rows: list[dict], repeats: set[str]) -> list[dict]:
    groups = defaultdict(list)
    keys = (*CHANNEL_FIELDS, "group", "timepoint", "organ")
    for row in rows:
        if not row["is_background"] and row["seq_id"] not in repeats:
            identity = ("mouse", row["mouse_id"]) if row["mouse_id"] else ("roi", row["seq_id"], row["roi_id"])
            groups[(*(row[key] for key in keys), identity)].append(row)
    observations = []
    for key, items in groups.items():
        values = {name: _mean(item[name] for item in items) for name in (
            "avg_re", "total_re", "bg_subtracted_avg_re", "bg_subtracted_total_re",
        )}
        observations.append(dict(zip(keys, key), **values))
    return observations


def _mean(values) -> float | None:
    valid = [item for item in values if item is not None]
    return mean(valid) if valid else None


def summarize(observations: list[dict], *, organ: bool) -> list[dict]:
    keys = (*CHANNEL_FIELDS, "group", "timepoint")
    if organ:
        keys += ("organ",)
    groups = defaultdict(list)
    for row in observations:
        if bool(row["organ"]) == organ:
            groups[tuple(row[key] for key in keys)].append(row)
    summary = []
    for labels, rows in groups.items():
        total = [row["total_re"] for row in rows if row["total_re"] is not None]
        corrected = [row["bg_subtracted_total_re"] for row in rows if row["bg_subtracted_total_re"] is not None]
        summary.append({
            **dict(zip(keys, labels)), "n_animals": len(rows), "n_valid": len(total),
            "n_background_corrected": len(corrected), "mean_avg_re": _mean(row["avg_re"] for row in rows),
            "mean_total_re": _mean(total), "sd_total_re": stdev(total) if len(total) > 1 else None,
            "mean_bg_subtracted_avg_re": _mean(row["bg_subtracted_avg_re"] for row in rows),
            "mean_bg_subtracted_total_re": _mean(corrected),
        })
    return summary


def _excel_sheet(workbook: Workbook, name: str, keys: tuple, rows: list[dict]) -> None:
    sheet = workbook.create_sheet(name)
    sheet.append(keys)
    for cell in sheet[1]:
        cell.fill = PatternFill("solid", fgColor="173844")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 22
    widths = [len(key) + 2 for key in keys]
    for row_number, row in enumerate(rows, 2):
        for index, key in enumerate(keys, 1):
            value = row.get(key)
            if isinstance(value, (tuple, list)):
                value = ", ".join(map(str, value))
            cell = sheet.cell(row=row_number, column=index)
            cell.value = value
            if isinstance(value, str):
                cell.data_type = "s"
            elif isinstance(value, float):
                cell.number_format = "0.000E+00" if key.endswith(("_re", "_ratio")) or key == "sbr" else "0.0000"
            if value is not None:
                widths[index - 1] = max(widths[index - 1], len(str(value)) + 2)
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = min(width, 55)
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = sheet.dimensions


def build_summary_workbook(
    metadata: list[dict], measurements: list[dict], group_summary: list[dict],
    organ_summary: list[dict], notes: list[dict],
) -> Workbook:
    workbook = Workbook()
    workbook.remove(workbook.active)
    _excel_sheet(workbook, "Sequence_Metadata", METADATA_FIELDS, metadata)
    _excel_sheet(workbook, "ROI_Measurements", MEASUREMENT_FIELDS, measurements)
    summary_keys = (*CHANNEL_FIELDS, "group", "timepoint")
    _excel_sheet(workbook, "Group_Timepoint_Summary", (*summary_keys, *SUMMARY_METRICS), group_summary)
    _excel_sheet(workbook, "Organ_Summary", (*summary_keys, "organ", *SUMMARY_METRICS), organ_summary)
    _excel_sheet(workbook, "QA_Notes", QA_FIELDS, notes)
    return workbook


def write_reports(
    output_dir: Path, metadata: list[dict], measurements: list[dict], group_summary: list[dict],
    organ_summary: list[dict], notes: list[dict], rois: dict[str, ROISet], audit: dict,
) -> None:
    directory = output_dir / "tables"
    directory.mkdir()
    with (directory / "roi_measurements.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, MEASUREMENT_FIELDS)
        writer.writeheader()
        writer.writerows(measurements)
    build_summary_workbook(metadata, measurements, group_summary, organ_summary, notes).save(directory / "summary.xlsx")
    save_rois(output_dir / "rois.json", rois)
    write_json(output_dir / "reporting_audit.json", audit)
