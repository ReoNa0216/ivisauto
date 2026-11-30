import csv
import os
from pathlib import Path

import pytest
from numpy.testing import assert_array_equal

from ivisauto.calibration import calibrate_sequence
from ivisauto.config import load_config, preset_path
from ivisauto.io_ivis import parse_metadata, scan_sequences
from ivisauto.living_image_adapter import export_living_image_copy, load_reviewed_rois, parse_analyzed_click_rois
from ivisauto.pipeline import prepare_frame
from ivisauto.quantify import quantify_rois, rasterize
from ivisauto.reporting import qa_notes
from ivisauto.roi_schema import DisplayLimits, ROISet


@pytest.mark.parametrize("native_rect", ["Square", "Rectangle"])
def test_native_roi_round_trip(tmp_path, make_sequence, native_rect):
    raw = tmp_path / "raw"
    click = make_sequence(raw, analyzed=(
        "*** ROIs:\t\n"
        "ROI 1:\tROI Type=Measurement;Shape=Circle;Xc=400;Yc=640;Width=200;Height=300;"
        "Angle=18.5;Label=左鼠;Subject ID=11;cm per pixel=.006875;\n"
        f"ROI 2:\tROI Type=Background;Shape={native_rect};Xc=1000;Yc=800;Width=160;Height=80;"
        "Angle=90;Label=Dark;cm per pixel=.006875;\n"
        "*** Other Section:\nKeep:\tYes\n"
    ))
    frame = prepare_frame(scan_sequences(raw)[0], load_config(preset_path("in_vivo_fluorescence_dir")))
    seq_id = frame.sequence.seq_id
    source = click / "AnalyzedClickInfo.txt"
    original = source.read_bytes()
    ellipse, rectangle = parse_analyzed_click_rois(source, (96, 96), 13.2)
    assert ellipse.geometry_px == pytest.approx(dict(cx=20, cy=32, rx=5, ry=7.5, angle_deg=18.5))
    assert (ellipse.roi_type, ellipse.label, ellipse.mouse_id) == ("Measurement", "左鼠", "11")
    assert rectangle.is_background and rectangle.roi_type == "Background"
    assert rectangle.geometry_px == pytest.approx(dict(x=46, y=38, width=8, height=4, angle_deg=90))
    y, x = rasterize(rectangle, (96, 96)).nonzero()
    assert (y.min(), y.max(), x.min(), x.max()) == (36, 43, 48, 51)

    grid = ROISet(96, 96, 13.2, (ellipse, rectangle))
    scales = {frame.calibrated.channel: DisplayLimits(10, 200, "YellowHot")}
    copied = export_living_image_copy([frame], {seq_id: grid}, scales, tmp_path / "output")
    native = copied / seq_id / click.name / source.name
    assert native.read_bytes().startswith(original[:2])
    assert parse_metadata(native)["other section"] == {"keep": "Yes"}
    reread = load_reviewed_rois(native.parent, [frame])[seq_id]
    for before, after in zip(grid.rois, reread.rois, strict=True):
        assert (before.label, before.roi_type) == (after.label, after.roi_type)
        assert before.geometry_px == pytest.approx(after.geometry_px)
        assert_array_equal(rasterize(before, grid.shape), rasterize(after, reread.shape))
    assert source.read_bytes() == original

    rows = quantify_rois(seq_id, frame.calibrated, ROISet(96, 96, 13.2, (ellipse,)))
    assert rows[0]["bg_subtracted_total_re"] is None
    notes = qa_notes(frame.sequence, frame.calibrated, rows, [])
    assert next(note for note in notes if note["code"] == "missing_valid_background")["severity"] == "info"


def test_4944_roi_gold_standard():
    reference = Path(os.environ.get(
        "IVISAUTO_REFERENCE_DIR", Path(__file__).resolve().parents[1] / "data" / "reference_from_owner",
    ))
    sequence_dir = reference / "PKI20261114104944_SEQ"
    table = reference / "4944_ROI.txt"
    if not sequence_dir.is_dir() or not table.is_file():
        pytest.skip("Owner-supplied 4944 reference samples are unavailable.")
    sequence, = scan_sequences(sequence_dir)
    image = calibrate_sequence(sequence)
    height, width = image.signal.shape
    rois = parse_analyzed_click_rois(sequence.click_dir / "AnalyzedClickInfo.txt", image.signal.shape, image.capture.fov_cm)
    rows = quantify_rois(sequence.seq_id, image, ROISet(width, height, image.capture.fov_cm, rois))
    with table.open(encoding="latin-1", newline="") as handle:
        records = list(csv.reader(handle, delimiter="\t"))[1:]
    metrics = ("total_re", "avg_re", "std_re", "min_re", "max_re")
    # Signed differences (%) from the official export on the unscaled native signal grid.
    baseline = [
        (-0.87753, -0.88884, 9.98055, -23.11326, 5.25177),
        (0.25515, 0.25171, 0.89494, -16.34320, 3.14281),
        (-5.66982, -5.67256, -1.06151, -20.86717, 1.59161),
    ]
    assert image.qc["calibration_scale_factor"] == 1.0
    for measured, official, expected in zip(rows, records, baseline, strict=True):
        assert measured["roi_id"] == measured["label"] == official[1]
        errors = [100 * (measured[key] / float(value) - 1) for key, value in zip(metrics, official[3:], strict=True)]
        assert errors == pytest.approx(expected, abs=0.01)
