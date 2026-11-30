import csv
from math import hypot

import numpy as np
import pytest
from numpy.testing import assert_allclose

from ivisauto.calibration import EFFICIENCY_UNIT, RADIANCE_UNIT, align_image, calibrate_sequence, filter_cosmic_rays
from ivisauto.io_ivis import GRAPH_SECTION, LUM_SECTION, parse_labels, read_sample_sheet, scan_sequences, write_sample_sheet


@pytest.mark.parametrize(
    "group,comment,mice,repeat,expected_organ",
    [
        ("G1", "L-11,12,13-R", ("11", "12", "13"), "", ""),
        ("G2, G3", "L-20,21,24-R, R2", ("20", "21", "24"), "R2", ""),
        ("G1.2", "L-11,12,10,13-R", ("11", "12", "10", "13"), "", ""),
        ("G2", "L-20,21,24-, R2+F4", ("20", "21", "24"), "R2", ""),
        ("G2", "", (), "", ""),
        ("G3", "32", ("32",), "", ""),
        ("Heart", "PBS-11,20,22", (), "", "Heart"),
    ],
)
def test_real_annotation_patterns(group, comment, mice, repeat, expected_organ):
    labels = parse_labels({"group": group, "comment1": comment, "time point": "1"}, "48h")
    assert (labels.group, labels.mouse_ids, labels.repeat_note, labels.organ, labels.timepoint) == (
        group, mice, repeat, expected_organ, "48h",
    )
    assert labels.is_repeat is bool(repeat)


def test_section_headers_with_inline_values_parse_cleanly(tmp_path):
    from ivisauto.io_ivis import LABEL_SECTION, parse_metadata

    sample = tmp_path / "AnalyzedClickInfo.txt"
    sample.write_text(
        "*** luminescent image:\tluminescent.TIF\nBinning Factor:\t4\n"
        "*** User Label Name Set:\tLiving Image Universal\nUser:\tLab\nGroup:\tG1\nComment1:\tL-11,12,13-R\n",
        encoding="utf-8",
    )
    parsed = parse_metadata(sample)
    assert parsed[LUM_SECTION]["binning factor"] == "4"
    assert parsed[LABEL_SECTION]["group"] == "G1"
    assert parsed[LABEL_SECTION]["comment1"] == "L-11,12,13-R"


def test_metadata_and_sample_sheet_round_trip(tmp_path, make_sequence):
    root = tmp_path / "batch"
    click = make_sequence(
        root, folder="48h_in_vitro_organs", raw_comment="fallback",
        analyzed=(
            "# labels from analysis\n*** USER LABEL NAME SET:\nGroup:\tLiver\n"
            "Comment1:\tPBS-11,20,22+WT-12,21+SKO-10,32+DKO-13,23,25\n"
            "Time Point:\t48 h\n*** Graph Controls:\nRaw Color Table Max:\t2000\n"
        ),
    )
    sequence, = scan_sequences(root)
    assert sequence.click_dir == click
    assert sequence.sequence_png.name == "PKI123_SEQ.PNG"
    assert sequence.sequence_info["sequence"]["count"] == "1"
    assert sequence.info[LUM_SECTION]["acquisition time"] == "14:20:01"
    assert sequence.info[GRAPH_SECTION]["raw color table max"] == "2000"
    assert sequence.labels.user == "Lab"
    assert sequence.labels.organ == "Liver"
    assert sequence.labels.timepoint == "48 h"
    assert sequence.labels.cohort_columns == (
        ("PBS", ("11", "20", "22")), ("WT", ("12", "21")),
        ("SKO", ("10", "32")), ("DKO", ("13", "23", "25")),
    )
    sheet = tmp_path / "sample_sheet.csv"
    write_sample_sheet(sheet, [sequence])
    assert read_sample_sheet(sheet) == [sequence]
    with sheet.open(encoding="utf-8-sig", newline="") as handle:
        row, = csv.DictReader(handle)
    row.update(click_dir=str(click.relative_to(tmp_path)), timepoint="48h", repeat_note="R2", is_repeat="true")
    with sheet.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, row.keys())
        writer.writeheader()
        writer.writerow(row)
    curated, = read_sample_sheet(sheet)
    assert curated.click_dir == click
    assert curated.labels.timepoint == "48h"
    assert curated.labels.is_repeat and curated.labels.repeat_note == "R2"


def test_sequence_ids_are_unique_and_stable_with_multiple_clicks(tmp_path, make_sequence):
    click = make_sequence(tmp_path / "batch")
    second_click = click.with_name("PKI123_002")
    second_click.mkdir()
    other = make_sequence(tmp_path / "batch", folder="12h_in_vivo")
    sequences = scan_sequences(tmp_path / "batch")
    assert len({item.seq_id for item in sequences}) == 3
    assert [seq.click_dir for seq in sequences] == [click, second_click, other]
    assert len(scan_sequences(click.parent)) == 2


@pytest.mark.parametrize("size,ref_size", [(240, 480), (480, 960)])
def test_radiant_efficiency_matches_physical_formula(tmp_path, make_sequence, size, ref_size):
    y, x = np.ogrid[:size, :size]
    yy, xx = np.ogrid[:ref_size, :ref_size]
    bias = (64 + (x + y) % 5).astype(np.uint16)
    counts = np.full((size, size), 220, dtype=np.uint16)
    counts[5, 5] = 62000
    reference = (1500 + 2 * yy + xx).astype(np.uint16)
    lum_ff = (1.05, 0.018, 0.0011, -0.00002, 0.000001, 0.4, -0.5)
    ref_ff = (0.82, 0.022, 0.004, 0.00003, -0.000002, -0.25, 0.35)
    make_sequence(
        tmp_path, counts=counts, bias=bias, reference=reference,
        lum_settings=(13.18, 4, 2, 0.5), ref_settings=(6.6, 2, 4, 1.25),
        camera={
            "Shelf Position C FF5 f/2 Coefs": ", ".join(map(str, lum_ff)),
            "Coef C-ccd at FOV 6.6, f4": "7100",
            "Shelf Position B FF5 f/4 Coefs": ", ".join(map(str, ref_ff)),
        },
    )
    image = calibrate_sequence(scan_sequences(tmp_path)[0], 1.7)
    assert image.unit == EFFICIENCY_UNIT
    assert image.qc["read_bias_source"] == "image"
    assert image.qc["cosmic_replaced_pixels"] == image.qc["saturated_pixels"] == 1
    assert image.qc["raw_color_table_max_ratio"] == pytest.approx(float(np.nanmax(image.signal)) / 3e10, rel=1e-12)
    hc = (6.62607015e-34 * 2.99792458e8 / (742.5e-9)) * 1e6
    factor = (4800 / 7100) * (1.25 / 0.5) * (2 / 4) ** 2 * 0.009471 / hc / (0.72 * 0.65)

    def response(row, column, fov, coefs):
        offset_x = (column + 0.5 - size / 2) * fov / size - coefs[5]
        offset_y = (row + 0.5 - size / 2) * fov / size - coefs[6]
        radius = hypot(offset_x, offset_y)
        return max(0.1, sum(coefs[k] * radius ** k for k in range(5)))

    for row, column in [(5, 5), (0, 0), (58, 134), (size - 1, size - 1)]:
        aligned = reference[2 * row:2 * row + 2, 2 * column:2 * column + 2].mean()
        expected = 1.7 * factor * (220 / response(row, column, 13.18, lum_ff)) / (
            aligned / response(row, column, 6.6, ref_ff)
        )
        assert image.signal[row, column] == pytest.approx(expected, rel=1e-12)


@pytest.mark.parametrize("subtype,reference,missing", [("fluorescent", None, True), ("luminescent", "uniform", False)])
def test_radiance_fallback_and_flat_field_floor(tmp_path, make_sequence, subtype, reference, missing):
    count = np.full((12, 12), 250, dtype=np.uint16)
    click = make_sequence(
        tmp_path, counts=count, reference=reference, subtype=subtype, bias_image=False,
        camera={"Shelf Position C FF5 f/2 Coefs": "0.01,0,0,0,0,0,0"},
    )
    click_info = click / "ClickInfo.txt"
    metadata = click_info.read_text(encoding="utf-8-sig")
    click_info.write_text(metadata.replace("745 nm", "-1").replace("800 nm", "Open"), encoding="utf-8")
    image = calibrate_sequence(scan_sequences(tmp_path)[0], 1.3)
    assert image.unit == RADIANCE_UNIT
    assert image.excitation_nm is None and image.emission_nm is None
    assert image.qc["ccd_saturation_level"] == 61000
    assert image.qc["missing_fluorescent_reference"] is missing
    assert image.qc["read_bias_source"] == "metadata"
    assert_allclose(image.signal, 1.3 * (250 * 4800) / (0.5 * 2 ** 2 * 0.1))


def test_zero_reference_and_noninteger_zoom(tmp_path, make_sequence):
    counts = np.full((12, 12), 250, dtype=np.uint16)
    reference = np.full((24, 24), 1000, dtype=np.uint16)
    reference[0:2, 0:2] = 0
    make_sequence(tmp_path, counts=counts, reference=reference)
    image = calibrate_sequence(scan_sequences(tmp_path)[0])
    assert np.isnan(image.signal[0, 0])
    assert np.isfinite(image.signal[1:, :]).all()
    assert image.qc["invalid_reference_pixels"] == 1
    y, x = np.ogrid[:5, :7]
    resized = align_image(y * 10 + x, (3, 4))
    new_y, new_x = np.ogrid[:3, :4]
    assert_allclose(resized, ((new_y + 0.5) * 5 / 3 - 0.5) * 10 + (new_x + 0.5) * 7 / 4 - 0.5)


def test_cosmic_filter_preserves_supported_peaks_and_negative_differences():
    difference = np.full((14, 14), -3.0)
    difference[0, 0] = 3000
    difference[2, 7] = 1500
    difference[8:10, 8:10] = [[1700, 430], [420, 410]]
    clean, count = filter_cosmic_rays(difference)
    assert count == 2
    assert clean[0, 0] == clean[2, 7] == -3
    assert_allclose(clean[8:10, 8:10], difference[8:10, 8:10])
