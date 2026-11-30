import csv
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from queue import Queue
from shutil import copyfile
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

import numpy as np
import pytest
from numpy.testing import assert_array_equal
from openpyxl import load_workbook
from PIL import Image

from ivisauto.config import ASSAYS, load_config, preset_path
from ivisauto.io_ivis import parse_metadata, scan_sequences
from ivisauto.pipeline import prepare_frame, run_analysis, staged_outputs

from conftest import paint_scene


PROJECT = Path(__file__).resolve().parents[1]
SHEETS = ["Sequence_Metadata", "ROI_Measurements", "Group_Timepoint_Summary", "Organ_Summary", "QA_Notes"]
OPENER = build_opener(ProxyHandler({}))


def command(*arguments):
    return [sys.executable, "-B", "-X", "utf8", "-m", "ivisauto", *map(str, arguments)]


def environment():
    return {**os.environ, "PYTHONPATH": str(PROJECT / "src")}


def cli(*arguments, returncode=0):
    result = subprocess.run(
        command(*arguments), cwd=PROJECT, env=environment(), check=False, capture_output=True,
        text=True, encoding="utf-8", timeout=35,
    )
    assert result.returncode == returncode, result.stdout + result.stderr
    return result


@contextmanager
def editor(*arguments):
    with subprocess.Popen(
        command("edit-rois", *arguments, "--no-browser", "--port", "0"), cwd=PROJECT, env=environment(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
    ) as process:
        stdout = Queue()
        reader = Thread(target=lambda: stdout.put(process.stdout.readline()), daemon=True)
        reader.start()
        try:
            banner = stdout.get(timeout=25)
            assert "http://127.0.0.1:" in banner, process.stderr.read()
            yield banner.split("http://", 1)[1].strip().rstrip("/")
        finally:
            if process.poll() is None:
                process.terminate()
            process.communicate(timeout=15)
            reader.join(timeout=5)


def request(address, path, body=None, headers=None):
    headers = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    return OPENER.open(Request("http://" + address + path, data=data, headers=headers), timeout=35)


def http_json(address, path, body=None):
    with request(address, path, body) as response:
        return json.load(response)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def workbook_rows(sheet):
    iterator = sheet.values
    keys = next(iterator)
    return [dict(zip(keys, row)) for row in iterator]


def test_cli_and_all_editor_routes(live_batch, tmp_path):
    original = {file: file.read_bytes() for file in live_batch.rglob("*") if file.is_file()}
    listed = cli("list-assays").stdout
    assert all(preset in listed for preset in ASSAYS)

    review = tmp_path / "inspection"
    cli("inspect", "--ivis-dir", live_batch, "--output-dir", review)
    inspection = read_json(review / "inspect.json")
    assert inspection["n_ready"] == inspection["n_sequences"] == 3
    assert inspection["errors"] == []
    assert [row["code"] for row in inspection["qa_notes"]] == ["repeat_shot"]
    samples = review / "sample_sheet.csv"
    assert [row["timepoint"] for row in read_csv(samples)] == ["2h", "6h", "6h"]

    previews = tmp_path / "previews"
    cli("preview", "--sample-sheet", samples, "--max-samples", 2, "--output-dir", previews)
    preview = read_json(previews / "preview.json")
    assert preview["n_sequences"] == 2
    assert_launcher(previews)
    assert len({(item["vmin"], item["vmax"]) for item in preview["figures"]}) == 1
    config = load_config(preset_path("in_vivo_fluorescence_dir"))
    frame = prepare_frame(scan_sequences(live_batch)[1], config)
    assert preview["figures"][0]["vmax"] == pytest.approx(frame.calibrated.signal[22:].max())
    assert preview["figures"][0]["vmax"] < frame.calibrated.signal.max()
    for item in preview["figures"]:
        with Image.open(previews / item["path"]) as picture:
            assert picture.width > picture.height

    result = tmp_path / "auto"
    cli("run-auto", "--sample-sheet", samples, "--output-dir", result, "--export-living-image")
    assert_launcher(result)
    assert len(list((result / "living_image_copy").rglob("AnalyzedClickInfo.txt"))) == 3
    auto = read_json(result / "reporting_audit.json")
    assert auto["excluded_repeat_seq_ids"] == ["PKI125_SEQ"]
    assert {item["kind"] for item in auto["figures"]} == {"qa", "montage", "timecourse"}
    assert all((result / item["path"]).is_file() for item in auto["figures"])
    summary_path = result / "tables" / "summary.xlsx"
    workbook = load_workbook(summary_path, read_only=True)
    try:
        assert workbook.sheetnames == SHEETS
        assert len(workbook_rows(workbook["Sequence_Metadata"])) == 3
        measurements = workbook_rows(workbook["ROI_Measurements"])
        assert len(measurements) == 12
        assert {"std_re", "min_re", "max_re"} <= measurements[0].keys()
        live = workbook_rows(workbook["Group_Timepoint_Summary"])
        assert [(row["timepoint"], row["n_animals"]) for row in live] == [("2h", 3), ("6h", 3)]
        assert workbook_rows(workbook["Organ_Summary"]) == []
        assert "repeat_shot" in {row["code"] for row in workbook_rows(workbook["QA_Notes"])}
    finally:
        workbook.close()

    with editor("--sample-sheet", samples, "--output-dir", result, "--rois", result / "rois.json") as address:
        with request(address, "/") as response:
            assert "text/html" in response.headers["Content-Type"]
            html = response.read().decode("utf-8")
            assert "ROI 复核" in html and "<canvas" in html and "pointermove" in html
            assert "·" not in html
            assert "导出 Living Image 复核副本" in html
            for name in ("fitCanvas", "actualSize", "copyCanvas", "slideMin", "slideMax", "autoScale", "totalValue", "avgValue"):
                assert f'id="{name}"' in html
            assert "<script src" not in html

        state = http_json(address, "/api/state")
        assert len(state["sequences"]) == 3 and not state["has_saved"]
        seq = state["sequences"][0]
        seq_id = seq["seq_id"]
        assert seq_id == "PKI123_SEQ"
        assert seq["auto_display"] == seq["display"]
        assert set(state["color_tables"]) == {"YellowHot", "ReverseRainbow", "Inferno"}
        render = "/api/render/" + quote(seq_id, safe="")
        pictures = {}
        for view in ("overlay", "white", "fluorescence"):
            query = urlencode({"view": view, "vmin": 1e30, "vmax": 2e30, "colormap": "Inferno"})
            with request(address, render + "?" + query) as response:
                assert response.headers["Content-Type"] == "image/png"
                with Image.open(BytesIO(response.read())) as picture:
                    assert picture.size == (96, 96)
                    pictures[view] = np.array(picture)
        assert_array_equal(pictures["overlay"], pictures["white"])
        assert not np.any(pictures["fluorescence"])
        with pytest.raises(HTTPError, match="404"):
            request(address, "/api/render/missing")
        with pytest.raises(HTTPError, match="400"):
            request(address, render + "?vmin=10&vmax=9")
        with pytest.raises(HTTPError, match="403"):
            request(address, "/api/state", headers={"Host": "remote.invalid"})
        with pytest.raises(HTTPError, match="400"):
            http_json(address, "/api/recompute", {})

        doc = state["rois"]
        rois = doc["sequences"][seq_id]["rois"]
        proposed = http_json(address, "/api/quantify", {"seq_id": seq_id, "rois": rois})
        assert proposed["measurements"][0]["mouse_id"] == "11"
        assert proposed["measurements"][0]["bg_avg_re"] > 0
        rois[0].update(label="=1+1", shape="rect", geometry_px={"x": 11, "y": 55, "width": 10, "height": 10})
        rois[0]["source"] = "reviewed"
        quant = http_json(address, "/api/quantify", {"seq_id": seq_id, "rois": rois})
        assert quant["measurements"][0]["pixel_count"] == 100
        assert quant["measurements"][0]["area_cm2"] == pytest.approx(100 * (13.2 / 96) ** 2)
        assert {"std_re", "min_re", "max_re"} <= quant["measurements"][0].keys()
        display = {"vmin": 2e6, "vmax": 9e7, "colormap": "ReverseRainbow"}
        for value in doc["sequences"].values():
            value["display"] = display.copy()
        with pytest.raises(HTTPError, match="403"):
            request(address, "/api/save", doc, {"Origin": "https://remote.invalid"})
        with pytest.raises(HTTPError, match="400"):
            http_json(address, "/api/save", {"version": 3})
        assert not (result / "reviewed_rois.json").exists()
        exported = http_json(address, "/api/export-living-image", doc)
        assert exported == {"path": str(result / "living_image_copy"), "sequences": 3}
        native = result / "living_image_copy" / seq_id
        graph = parse_metadata(native / "SequenceInfo.txt")["graph controls"]
        assert graph == {"color range mode": "manualAll", "color table": "ReverseRainbow",
                         "color table min": "2000000", "color table max": "90000000"}
        native_rois = native / "PKI123_001" / "AnalyzedClickInfo.txt"
        text = native_rois.read_text(encoding="utf-8-sig")
        assert "Shape=Square;" in text and "Label==1+1;" in text
        saved = http_json(address, "/api/save", doc)
        assert saved["path"] == "reviewed_rois.json"
        loaded = http_json(address, "/api/state")
        assert loaded["has_saved"]
        assert loaded["sequences"][0]["display"] == display
        assert read_json(result / saved["path"])["sequences"][seq_id]["rois"][0]["geometry_cm"]["width"] == pytest.approx(
            10 * 13.2 / 96,
        )

        reviewed = http_json(address, "/api/recompute", {})
        assert reviewed == {"path": "reviewed_run/", "sequences": 3, "rois": 12}
        assert http_json(address, "/api/recompute", {}) == reviewed  # Safe to repeat in the same destination.

    finalized = result / reviewed["path"]
    audit = read_json(finalized / "reporting_audit.json")
    assert audit["roi_source"] == "reviewed"
    assert all(item["vmin"] == display["vmin"] for item in audit["figures"] if item["kind"] in {"qa", "montage"})
    with (finalized / "tables" / "roi_measurements.csv").open(encoding="utf-8-sig", newline="") as handle:
        finalized_row = next(csv.DictReader(handle))
    assert finalized_row["label"] == "=1+1" and finalized_row["pixel_count"] == "100"
    assert {"std_re", "min_re", "max_re"} <= finalized_row.keys()
    workbook = load_workbook(finalized / "tables" / "summary.xlsx", read_only=True)
    try:
        label = workbook["ROI_Measurements"]["D2"]
        assert label.value == "=1+1" and label.data_type == "s"
    finally:
        workbook.close()
    replay = tmp_path / "replay"
    cli("run-from-rois", "--sample-sheet", samples, "--rois", result / saved["path"], "--output-dir", replay)
    assert (replay / "tables" / "roi_measurements.csv").read_bytes() == (
        finalized / "tables" / "roi_measurements.csv"
    ).read_bytes()
    native_rois.write_text(text.replace("Label==1+1;", "Label=Living Image review;"), encoding="utf-8-sig")
    native_replay = tmp_path / "native_replay"
    cli("run-from-rois", "--sample-sheet", samples, "--rois", result / "living_image_copy",
        "--output-dir", native_replay)
    native_row = read_csv(native_replay / "tables" / "roi_measurements.csv")[0]
    assert native_row["label"] == "Living Image review" and native_row["pixel_count"] == "100"
    assert native_row["total_re"] == finalized_row["total_re"]
    assert original == {file: file.read_bytes() for file in live_batch.rglob("*") if file.is_file()}


def assert_launcher(output):
    launcher = (output / "打开ROI微调器.bat").read_bytes().decode("utf-8")
    assert "chcp 65001\r\n" in launcher.replace(" >nul", "")
    expected = sys.executable.replace("%", "%%")
    assert f'set "ivisauto_generated_python={expected}"' in launcher
    assert "IVISAUTO_PYTHON" in launcher and "where.exe python.exe" in launcher
    assert "PYTHONPATH" not in launcher and "import ivisauto" in launcher
    assert 'edit-rois --sample-sheet "%ivisauto_batch%\\sample_sheet.csv" --output-dir "%ivisauto_batch%"' in launcher
    assert "pause" in launcher and "--no-browser" not in launcher


def test_public_launchers_have_no_absolute_environment_path():
    import re

    for path in (PROJECT / "启动ROI微调器.bat", PROJECT / "src/ivisauto/_editor_launcher.bat"):
        assert not re.search(r"[a-zA-Z]:[/\\]", path.read_text(encoding="utf-8"))
    template = (PROJECT / "src/ivisauto/_editor_launcher.bat").read_text(encoding="utf-8")
    assert 'if exist "%ivisauto_config%" (' in template


@pytest.mark.parametrize("quiet", [False, True])
def test_edit_rois_browser_option(live_batch, tmp_path, monkeypatch, quiet):
    from ivisauto.cli import main

    opened = []
    monkeypatch.setattr("ivisauto.cli.webbrowser.open", opened.append)
    monkeypatch.setattr("ivisauto.web_editor.ThreadingHTTPServer.serve_forever", lambda self: None)
    arguments = ["edit-rois", "--ivis-dir", str(live_batch), "--output-dir", str(tmp_path / "editor")]
    assert main(arguments + (["--no-browser"] if quiet else [])) == 0
    if quiet:
        assert opened == []
    else:
        url, = opened
        assert url.startswith("http://127.0.0.1:")


@pytest.mark.skipif(os.name != "nt", reason="Windows batch launcher")
def test_root_launcher_dispatches_drag_and_latest_batch(tmp_path):
    launcher = tmp_path / "启动ROI微调器.bat"
    copyfile(PROJECT / launcher.name, launcher)
    for name, timestamp in (("first batch", 1000000000), ("second batch", 1100000000)):
        batch = tmp_path / "results" / name
        batch.mkdir(parents=True)
        samples = batch / "sample_sheet.csv"
        samples.touch()
        (batch / "打开ROI微调器.bat").write_text(f"@echo {name}\n", encoding="ascii")
        os.utime(samples, (timestamp, timestamp))
    (tmp_path / "results" / "no sample sheet").mkdir()
    for arguments, expected in (([], "second batch"), (["results\\first batch"], "first batch")):
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", launcher.name, *arguments], cwd=tmp_path, capture_output=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected.encode("ascii")


@pytest.mark.parametrize(
    "assay,group,comment,objects,expected",
    [
        ("ex_vivo_single_mouse_organs", "G2", "21",
         [(30, 27, 9, 7), (66, 28, 8, 8), (22, 66, 7, 7), (48, 66, 8, 7), (76, 66, 8, 7)],
         {"Heart", "Lung", "Liver", "Spleen", "Kidney"}),
        ("ex_vivo_organ_cohort_grid", "Liver", "PBS-11,20,22+WT-12,21",
         [(23, 25, 7, 7), (23, 48, 7, 7), (24, 74, 7, 7), (67, 25, 7, 7), (66, 50, 7, 7)], {"Liver"}),
    ],
)
def test_ex_vivo_presets_generate_organ_summary(tmp_path, make_sequence, assay, group, comment, objects, expected):
    raw = tmp_path / "batch"
    photo, counts = paint_scene((96, 96), [(*obj, 500 + 50 * i) for i, obj in enumerate(objects)])
    make_sequence(raw, photo=photo, counts=counts, folder="48h_in_vitro_organs", raw_group=group, raw_comment=comment)
    output = tmp_path / "output"
    cli("run-auto", "--ivis-dir", raw, "--config", preset_path(assay), "--output-dir", output)
    assert {figure["kind"] for figure in read_json(output / "reporting_audit.json")["figures"]} == {
        "qa", "montage", "organs",
    }
    workbook = load_workbook(output / "tables" / "summary.xlsx", read_only=True)
    try:
        assert workbook.sheetnames == SHEETS
        rows = workbook_rows(workbook["Organ_Summary"])
        assert {row["organ"] for row in rows} == expected
        assert sum(row["n_animals"] for row in rows) == len(objects)
        assert all(row["mean_total_re"] > 0 for row in rows)
    finally:
        workbook.close()


def test_inspect_reports_incomplete_acquisition_and_protects_data(tmp_path, make_sequence):
    raw = tmp_path / "data" / "batch"
    click = make_sequence(raw)
    (click / "photograph.TIF").unlink()
    output = tmp_path / "inspect.json"
    cli("inspect", "--data-dir", raw, "--output", output, returncode=1)
    report = read_json(output)
    assert report["n_ready"] == 0
    assert report["errors"][0]["seq_id"] == "PKI123_SEQ"
    assert "Missing photograph.TIF" in report["errors"][0]["error"]
    forbidden = raw.parent / "wrong-output"
    result = cli("inspect", "--sample-sheet", tmp_path / "sample_sheet.csv", "--output-dir", forbidden, returncode=1)
    assert "outside the raw IVIS directories" in result.stderr
    assert not forbidden.exists()


def test_failed_run_preserves_prior_reports(live_batch, tmp_path, monkeypatch):
    config = load_config(preset_path("in_vivo_fluorescence_dir"))
    frames = [prepare_frame(sample, config) for sample in scan_sequences(live_batch)[:1]]
    output = tmp_path / "result"
    run_analysis(frames, config, output, preview=True)
    prior = {path: path.read_bytes() for path in output.rglob("*") if path.is_file()}

    def failing_plot(*args):
        raise OSError("cannot render")

    monkeypatch.setattr("ivisauto.pipeline.plot_preview", failing_plot)
    with pytest.raises(OSError, match="cannot render"):
        run_analysis(frames, config, output, preview=True)
    assert prior == {path: path.read_bytes() for path in output.rglob("*") if path.is_file()}


def test_failed_publish_rolls_back_previous_reports(live_batch, tmp_path, monkeypatch):
    output = tmp_path / "result"
    output.mkdir()
    prior = {"figures": b"prior figures", "tables": b"prior tables", "reporting_audit.json": b"prior audit"}
    for name, contents in prior.items():
        (output / name).write_bytes(contents)
    rename = Path.rename

    def fail_installing_tables(path, target):
        if path.parent.name == "new" and path.name == "tables":
            raise PermissionError("output open elsewhere")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_installing_tables)
    with pytest.raises(PermissionError, match="output open elsewhere"):
        with staged_outputs(output, scan_sequences(live_batch)) as staging:
            for name in prior:
                (staging / name).write_bytes(b"new")
    assert {path.name: path.read_bytes() for path in output.iterdir()} == prior


def test_radiance_fallback_gets_its_own_color_scale_and_summary(tmp_path, make_sequence):
    raw = tmp_path / "batch"
    photo, counts = paint_scene((96, 96), [(18, 55, 8, 16, 300), (47, 55, 8, 16, 500), (76, 55, 8, 16, 700)])
    make_sequence(raw, photo=photo, counts=counts)
    make_sequence(raw, name="PKI124_SEQ", photo=photo, counts=counts, reference=None)
    config = load_config(preset_path("in_vivo_fluorescence_dir"))
    frames = [prepare_frame(item, config) for item in scan_sequences(raw)]
    output = tmp_path / "output"
    audit = run_analysis(frames, config, output)
    montages = [figure for figure in audit["figures"] if figure["kind"] == "montage"]
    assert [(figure["channel"][0], len(figure["seq_ids"])) for figure in montages] == [
        ("Radiant Efficiency", 1), ("Radiance", 1),
    ]
    assert any(row["code"] == "missing_fluorescent_reference" for row in audit["qa_notes"])
    workbook = load_workbook(output / "tables" / "summary.xlsx", read_only=True)
    try:
        rows = workbook_rows(workbook["Group_Timepoint_Summary"])
        assert {row["quantity"]: row["n_animals"] for row in rows} == {"Radiant Efficiency": 3, "Radiance": 3}
    finally:
        workbook.close()
