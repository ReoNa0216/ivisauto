from dataclasses import replace
from math import pi

import numpy as np
import pytest
from numpy.testing import assert_array_equal

from ivisauto.calibration import CalibratedImage, Capture, EFFICIENCY_UNIT
from ivisauto.config import load_config, preset_path
from ivisauto.io_ivis import parse_labels
from ivisauto.quantify import quantify_rois, rasterize
from ivisauto.roi_schema import ROI, ROISet, decode_rois, encode_rois, load_rois, save_rois
from ivisauto.segmentation import propose_rois

from conftest import paint_scene


def test_live_rack_mask_and_left_to_right_mouse_order():
    shape = (98, 146)
    locations = [(18, 62, 10, 20, 900), (51, 62, 11, 19, 480), (88, 63, 12, 20, 360), (126, 58, 10, 21, 610)]
    photo, counts = paint_scene(shape, locations, rack=True)
    config = load_config(preset_path("in_vivo_fluorescence_dir"))
    labels = parse_labels({"group": "G1.2", "comment1": "L-11,12,10,13-R", "time point": "6h"})
    rois, notes = propose_rois(photo, counts.astype(float), labels, config)
    assert notes == []
    assert [roi.mouse_id for roi in rois[:-1]] == ["11", "12", "10", "13"]
    assert len({(roi.geometry_px["rx"], roi.geometry_px["ry"]) for roi in rois[:-1]}) == 1
    for roi, (x, y, *_) in zip(rois, locations):
        assert roi.geometry_px["cx"] == pytest.approx(x, abs=2)
        assert roi.geometry_px["cy"] == pytest.approx(y, abs=2)
        assert roi.group == "G1.2" and roi.timepoint == "6h"
        assert roi.geometry_px["cy"] - roi.geometry_px["ry"] >= 22
    assert rois[-1].is_background
    background = rasterize(rois[-1], shape)
    assert np.all(counts[background] == 22)
    assert not background[:22].any()
    assert all(not (background & rasterize(roi, shape)).any() for roi in rois[:-1])
    separate = replace(config, segmentation=replace(
        config.segmentation, uniform_roi_size=False, include_background_roi=False,
    ))
    individual, _ = propose_rois(photo, counts.astype(float), labels, separate)
    assert len(individual) == len(locations) and not any(roi.is_background for roi in individual)
    assert len({(roi.geometry_px["rx"], roi.geometry_px["ry"]) for roi in individual}) > 1


def test_touching_mice_use_slots_and_unresolved_groups_are_flagged():
    shape = (100, 125)
    objects = [(21, 63, 13, 18, 420), (57, 63, 23, 18, 480), (95, 63, 19, 18, 490)]
    photo, signal = paint_scene(shape, objects, rack=True)
    labels = parse_labels({"group": "G2, G3", "comment1": "L-20,21,24-R, R2"})
    cfg = load_config(preset_path("in_vivo_fluorescence_dir"))
    rois, notes = propose_rois(photo, signal.astype(float), labels, cfg)
    assert [roi.mouse_id for roi in rois if not roi.is_background] == ["20", "21", "24"]
    assert [roi.geometry_px["cx"] for roi in rois[:-1]] == sorted(roi.geometry_px["cx"] for roi in rois[:-1])
    assert any(note.startswith("mouse_count_mismatch") for note in notes)
    assert any(note.startswith("mouse_group_ambiguous") for note in notes)


def test_single_mouse_organs_local_contrast_signal_and_row_order():
    shape = (112, 144)
    objects = [(44, 31, 14, 10, 490), (102, 29, 12, 7, 680),
               (29, 77, 10, 6, 300), (70, 77, 11, 5, 190), (112, 81, 8, 7, 600)]
    photo, signal = paint_scene(shape, objects)
    photo[75:90, 102:121] = 950  # The kidney is visible in signal only.
    signal[21:41, 30:58] = 22  # The liver is visible in white light only.
    labels = parse_labels({"group": "G2", "comment1": "21", "time point": "48h"})
    config = load_config(preset_path("ex_vivo_single_mouse_organs"))
    rois, notes = propose_rois(photo, signal.astype(float), labels, config)
    assert not notes
    assert [roi.organ for roi in rois[:-1]] == ["Liver", "Lung", "Heart", "Spleen", "Kidney"]
    for roi, (x, y, *_) in zip(rois, objects):
        assert (roi.mouse_id, roi.group, roi.timepoint) == ("21", "G2", "48h")
        assert roi.geometry_px["cx"] == pytest.approx(x, abs=2)
        assert roi.geometry_px["cy"] == pytest.approx(y, abs=2)
    assert (signal[rasterize(rois[-1], shape)] == 22).all()


def test_cohort_grid_pairs_top_to_bottom_with_unequal_column_heights():
    shape = (120, 160)
    objects = [
        (20, 27, 7, 6, 600), (19, 57, 7, 6, 350), (22, 87, 7, 6, 400),
        (62, 29, 8, 7, 300), (59, 62, 9, 7, 725),
        (98, 28, 6, 6, 560), (102, 61, 8, 6, 520),
        (137, 25, 7, 6, 350), (139, 55, 8, 6, 540), (138, 85, 7, 6, 660),
    ]
    photo, signal = paint_scene(shape, objects)
    config = load_config(preset_path("ex_vivo_organ_cohort_grid"))
    labels = parse_labels({"group": "Liver", "comment1": "PBS-11,20,22+WT-12,21+SKO-10,32+DKO-13,23,25"})
    rois, notes = propose_rois(photo, signal.astype(float), labels, config)
    assert not notes
    assert [(roi.group, roi.mouse_id) for roi in rois[:-1]] == [
        (group, mouse) for group, mice in labels.cohort_columns for mouse in mice
    ]
    assert {roi.organ for roi in rois[:-1]} == {"Liver"}
    assert np.all(signal[rasterize(rois[-1], shape)] == 22)


def test_blank_unlabelled_acquisition_gets_background_and_qa():
    config = load_config(preset_path("ex_vivo_single_mouse_organs"))
    image = np.zeros((32, 32))
    rois, hints = propose_rois(image, image, parse_labels({}), config)
    assert len(rois) == 1 and rois[0].is_background
    assert any(hint.startswith("no_foreground") for hint in hints)


def test_missing_cohort_column_requests_identity_review():
    shape = (96, 96)
    objects = [(24, 26, 7, 6, 300), (23, 51, 7, 6, 600), (25, 76, 7, 6, 500)]
    photo, signal = paint_scene(shape, objects)
    labels = parse_labels({"group": "Liver", "comment1": "PBS-11,20,22+WT-12,21"})
    config = load_config(preset_path("ex_vivo_organ_cohort_grid"))
    rois, notes = propose_rois(photo, signal.astype(float), labels, config)
    assert all(not roi.group and not roi.mouse_id for roi in rois)
    assert any(note.startswith("cohort_columns_unresolved") for note in notes)


def test_pixel_centre_rasterization_for_all_geometries():
    rect = ROI("r", "rect", {"x": 0.5, "y": 0.5, "width": 2, "height": 2})
    assert_array_equal(rasterize(rect, (4, 4)), [[1, 1, 0, 0], [1, 1, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]])
    ellipse = ROI("e", "ellipse", {"cx": 4.5, "cy": 4.5, "rx": 2.4, "ry": 0.55, "angle_deg": 90})
    expected = np.zeros((9, 9), dtype=bool)
    expected[2:7, 4] = True
    assert_array_equal(rasterize(ellipse, (9, 9)), expected)
    polygon = ROI("p", "polygon", {"vertices": [[0, 0], [4, 0], [4, 4], [2, 2], [0, 4]]})
    assert_array_equal(rasterize(polygon, (4, 4)), [[1, 1, 1, 1], [1, 1, 1, 1], [1, 1, 1, 1], [1, 0, 0, 1]])
    outside = replace(rect, geometry_px={"x": -2, "y": -2, "width": 3, "height": 3})
    assert rasterize(outside, (4, 4)).sum() == 1


def test_quantification_background_union_area_flux_sbr_and_saturation():
    signal = np.full((6, 8), 20.0)
    signal[:2, :3] = [[2, 4, 6], [2, 4, 6]]
    raw = np.full(signal.shape, 1000, dtype=np.uint16)
    raw[3, 3:5] = [57950, 57949]
    image = CalibratedImage(signal, raw, Capture(4, 2, 2, 1), "Radiant Efficiency", EFFICIENCY_UNIT,
                            "[p/s] / [uW/cm^2]", 745.0, 800.0, {"ccd_saturation_level": 61000})
    main = ROI("a", "rect", {"x": 3, "y": 3, "width": 2, "height": 2}, label="Main")
    bg_a = ROI("b1", "rect", {"x": 0, "y": 0, "width": 3, "height": 2}, is_background=True)
    bg_b = ROI("b2", "rect", {"x": 0, "y": 0, "width": 2, "height": 2}, is_background=True)
    grid = ROISet(8, 6, 4, (main, bg_a, bg_b))
    row, *background = quantify_rois("IVIS", image, grid)
    assert row["pixel_count"] == row["valid_pixels"] == 4
    assert row["area_cm2"] == 1
    assert row["avg_re"] == 20
    assert (row["std_re"], row["min_re"], row["max_re"]) == (0, 20, 20)
    assert row["total_re"] == pytest.approx(4 * pi * 20)
    assert row["bg_avg_re"] == 4
    assert row["bg_subtracted_avg_re"] == 16
    assert row["bg_subtracted_total_re"] == pytest.approx(4 * pi * 16)
    assert row["sbr"] == 5
    assert row["saturated_pixels"] == 1 and row["saturated_fraction"] == 0.25
    assert background[0]["bg_subtracted_avg_re"] is None
    assert background[0]["std_re"] == pytest.approx(np.std([2, 4, 6]))
    assert (background[0]["min_re"], background[0]["max_re"]) == (2, 6)
    signal[3, 3] = np.nan
    invalid = quantify_rois("IVIS", image, grid)[0]
    assert invalid["valid_pixels"] == 3 and invalid["total_re"] is None
    assert all(invalid[key] is None for key in ("std_re", "min_re", "max_re"))
    signal[3, 3] = 20
    signal[:2, :3] = -2
    assert quantify_rois("IVIS", image, grid)[0]["sbr"] == 20 / 1e-12
    without_background, = quantify_rois("IVIS", image, replace(grid, rois=(main,)))
    assert without_background["sbr"] is None
    overlapping = replace(grid, rois=(main, replace(main, id="same-region", is_background=True)))
    assert quantify_rois("IVIS", image, overlapping)[0]["background_overlap_pixels"] == 4


def test_versioned_roi_document_and_geometry_conversion(tmp_path):
    roi = ROI("e", "ellipse", {"cx": 9, "cy": 6, "rx": 4, "ry": 2, "angle_deg": 20}, timepoint="24h")
    document = {"seq": ROISet(16, 12, 8, (roi,))}
    raw = encode_rois(document)
    assert raw["version"] == 1
    assert raw["sequences"]["seq"]["rois"][0]["geometry_cm"] == {
        "cx": 0.5, "cy": 0, "rx": 2, "ry": 1, "angle_deg": 20,
    }
    assert decode_rois(raw) == document
    file = tmp_path / "rois.json"
    save_rois(file, document)
    assert load_rois(file) == document
    invalid = encode_rois(document)
    invalid["sequences"]["seq"]["rois"] *= 2
    with pytest.raises(ValueError, match="unique"):
        decode_rois(invalid)
    with pytest.raises(ValueError, match="version"):
        decode_rois({"version": 2})
