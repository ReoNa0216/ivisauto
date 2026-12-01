import csv
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from copy import deepcopy
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from queue import Queue
from shutil import copyfile, which
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

import numpy as np
import pytest
from numpy.testing import assert_array_equal
from openpyxl import load_workbook
from PIL import Image

from ivisauto.config import ASSAYS, load_config, preset_path
from ivisauto.io_ivis import parse_metadata, scan_sequences
from ivisauto.pipeline import prepare_frame, run_analysis, staged_outputs
from ivisauto.web_editor import create_server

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


@contextmanager
def local_editor(workspace, **options):
    with create_server(workspace_root=workspace, **options) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield f"127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=5)


def request(address, path, body=None, headers=None):
    headers = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    return OPENER.open(Request("http://" + address + path, data=data, headers=headers), timeout=35)


def http_json(address, path, body=None, headers=None):
    with request(address, path, body, headers) as response:
        return json.load(response)


def assert_api_error(address, path, body, status, message, headers=None):
    with pytest.raises(HTTPError) as captured:
        http_json(address, path, body, headers)
    with captured.value as response:
        assert response.code == status
        assert message in json.load(response)["error"]


def load_directory(address, raw, output, **options):
    return http_json(address, "/api/load-directory", {"path": str(raw), "output_dir": str(output), **options})


@pytest.fixture
def loaded_editor(live_batch, tmp_path):
    output = tmp_path / "复核 output"
    with local_editor(tmp_path) as address:
        yield address, load_directory(address, live_batch, output), output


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
            assert html == (PROJECT / "src/ivisauto/_editor.html").read_bytes().decode("utf-8")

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


@pytest.mark.parametrize("prefill", [False, True])
def test_editor_starts_empty(tmp_path, prefill):
    initial = tmp_path / "原始批次"
    initial.mkdir()
    options = ["--initial-path", initial.name] if prefill else []
    with editor("--workspace-root", tmp_path, *options) as address:
        state = http_json(address, "/api/state")
        assert state["loaded"] is False and state["has_saved"] is False
        assert state["session"] is None and state["sequences"] == []
        assert state["rois"] == {"version": 1, "sequences": {}}
        assert state["workspace_root"] == str(tmp_path)
        assert state["initial_path"] == (str(initial) if prefill else None)
        assert {item["id"] for item in state["presets"]} == set(ASSAYS)
        assert set(state["color_tables"]) == {"YellowHot", "ReverseRainbow", "Inferno"}
        assert_api_error(address, "/api/quantify-all", {}, 400, "Load an IVIS directory first")
    assert list(tmp_path.iterdir()) == [initial]


@pytest.mark.parametrize("outcome,kind", [("cancelled", "directory"), ("selected", "json"), ("unavailable", "directory")])
def test_browse_directory_reports_native_picker_outcomes(tmp_path, monkeypatch, outcome, kind):
    folder = tmp_path / "采集目录"
    folder.mkdir()
    chosen = folder / "复核 ROI.json"
    chosen.touch()
    calls = []

    def pick(initial_dir, requested_kind):
        calls.append((initial_dir, requested_kind))
        if outcome == "unavailable":
            raise OSError("no native picker")
        return chosen if outcome == "selected" else None

    monkeypatch.setattr("ivisauto.web_editor.browse_directory", pick)
    with local_editor(tmp_path, initial_path=folder) as address:
        body = {"kind": kind, **({"path": str(chosen)} if kind == "json" else {})}
        assert http_json(address, "/api/browse-directory", body) == {
            "path": str(chosen) if outcome == "selected" else None,
            "cancelled": outcome == "cancelled", "available": outcome != "unavailable",
        }
        assert_api_error(address, "/api/browse-directory", {"kind": "image"}, 400, "Choose a directory or a JSON file")
    assert calls == [(folder, kind)]


def test_inspect_directory_recognizes_raw_result_and_invalid_paths(live_batch, tmp_path):
    with local_editor(tmp_path) as address:
        report = http_json(address, "/api/inspect-directory", {"path": live_batch.name})
        assert report["compliant"] and report["kind"] == "raw_ivis_dir"
        assert report["resolved_path"] == str(live_batch)
        assert report["detected_preset"] == report["assay"] == "in_vivo_fluorescence_dir"
        assert report["n_ready"] == report["n_sequences"] == 3 and report["n_errors"] == 0
        assert report["blockers"] == report["errors"] == []
        assert not report["has_existing_rois"] and not report["can_skip_errors"]
        assert [(item["code"], item["seq_id"]) for item in report["warnings"]] == [("repeat_shot", "PKI125_SEQ")]
        assert report["channels"] == [{"quantity": "Radiant Efficiency", "unit": "[p/s/cm^2/sr] / [uW/cm^2]",
                                       "excitation_nm": 745, "emission_nm": 800, "n_sequences": 3}]
        output = Path(report["output_dir"])
        assert output.parent == tmp_path / "results" and not output.parent.exists()

        loaded = load_directory(address, live_batch, output)
        previous = list(output.iterdir())
        result = http_json(address, "/api/inspect-directory", {"path": str(output)})
        assert result["kind"] == "result_dir" and result["compliant"] and result["has_existing_rois"]
        assert result["output_dir"] == str(output) and result["assay"] == report["assay"]
        assert result["n_sequences"] == result["n_ready"] == 3
        redirected = http_json(address, "/api/inspect-directory", {
            "path": str(output), "output_dir": str(tmp_path / "different output"),
        })
        assert not redirected["compliant"] and "沿用所在目录" in "".join(redirected["blockers"])
        assert list(output.iterdir()) == previous

        empty = tmp_path / "empty"
        empty.mkdir()
        for path, reason in [(empty, "sample_sheet.csv"), (tmp_path / "missing", "已存在的目录")]:
            invalid = http_json(address, "/api/inspect-directory", {"path": str(path)})
            assert invalid["kind"] == "invalid" and not invalid["compliant"]
            assert reason in "".join(invalid["blockers"]) and invalid["output_dir"] is None
        assert http_json(address, "/api/state") == loaded


def test_directory_inspection_skips_failed_sequences_and_prevents_overwrite(live_batch, tmp_path, make_sequence):
    incomplete = make_sequence(live_batch, name="PKI126_SEQ")
    (incomplete / "photograph.TIF").unlink()
    original = {path: path.read_bytes() for path in live_batch.rglob("*") if path.is_file()}
    prior = tmp_path / "existing output"
    prior.mkdir()
    sentinel = prior / "important.txt"
    sentinel.write_bytes(b"existing output")
    target = tmp_path / "new output"
    request_body = {"path": str(live_batch), "output_dir": str(target)}
    with local_editor(tmp_path) as address:
        state = http_json(address, "/api/state")
        report = http_json(address, "/api/inspect-directory", request_body)
        assert not report["compliant"] and report["can_skip_errors"]
        assert (report["n_sequences"], report["n_ready"], report["n_errors"]) == (4, 3, 1)
        failed, = report["errors"]
        assert failed["seq_id"] == "PKI126_SEQ" and "Missing photograph.TIF" in failed["error"]
        assert_api_error(address, "/api/load-directory", request_body, 400, "Missing photograph.TIF")
        assert http_json(address, "/api/state") == state and not target.exists()

        for destination, reason in ((prior, "拟输出路径已存在"), (live_batch / "nested", "outside the raw IVIS"),
                                    (tmp_path, "outside the raw IVIS")):
            body = {**request_body, "output_dir": str(destination), "skip_invalid": True}
            blocked = http_json(address, "/api/inspect-directory", body)
            assert not blocked["compliant"] and not blocked["can_skip_errors"]
            assert reason in "".join(blocked["blockers"])
            assert_api_error(address, "/api/load-directory", body, 400, reason)
        assert sentinel.read_bytes() == b"existing output" and list(prior.iterdir()) == [sentinel]
        assert http_json(address, "/api/state") == state

        eligible = http_json(address, "/api/inspect-directory", {**request_body, "skip_invalid": True})
        assert eligible["compliant"] and not target.exists()
        loaded = load_directory(address, live_batch, target, skip_invalid=True)
        assert loaded["session"]["skipped_seq_ids"] == ["PKI126_SEQ"]
        ready_ids = [item["seq_id"] for item in loaded["sequences"]]
        assert ready_ids == ["PKI123_SEQ", "PKI124_SEQ", "PKI125_SEQ"]
        assert [item["seq_id"] for item in read_csv(target / "sample_sheet.csv")] == ready_ids
        assert set(read_json(target / "rois.json")["sequences"]) == set(ready_ids)
    assert original == {path: path.read_bytes() for path in live_batch.rglob("*") if path.is_file()}


def test_load_directory_publishes_initial_files_before_switching_session(loaded_editor, tmp_path, make_sequence, monkeypatch):
    address, before, first_output = loaded_editor
    assert before["loaded"] and not before["has_saved"]
    assert {file.name for file in first_output.iterdir()} == {"sample_sheet.csv", "打开ROI微调器.bat", "rois.json"}
    assert_launcher(first_output)
    samples = read_csv(first_output / "sample_sheet.csv")
    assert [row["seq_id"] for row in samples] == [row["seq_id"] for row in before["sequences"]]
    initial = read_json(first_output / "rois.json")
    assert initial["assay"] == before["session"]["assay"]
    assert {key: initial[key] for key in ("version", "sequences")} == before["rois"]
    assert http_json(address, "/api/state") == before

    second = tmp_path / "second acquisition"
    make_sequence(second, name="PKI200_SEQ")
    target = tmp_path / "second output"
    previous_outputs = {path: path.read_bytes() for path in first_output.iterdir()}

    def fail_launcher(directory, config):
        assert (directory / "sample_sheet.csv").is_file()
        raise OSError("cannot write launcher")

    with monkeypatch.context() as patch:
        patch.setattr("ivisauto.pipeline._write_editor_launcher", fail_launcher)
        assert_api_error(address, "/api/load-directory", {"path": str(second), "output_dir": str(target)},
                         500, "cannot write launcher")
    assert not target.exists()
    assert http_json(address, "/api/state") == before
    assert previous_outputs == {path: path.read_bytes() for path in first_output.iterdir()}

    after = load_directory(address, second, target)
    assert after["session"]["id"] != before["session"]["id"]
    assert [seq["seq_id"] for seq in after["sequences"]] == ["PKI200_SEQ"]
    assert after["session"]["output_dir"] == str(target)
    assert (target / "sample_sheet.csv").is_file() and (target / "rois.json").is_file()
    assert_launcher(target)
    stale_headers = {"X-IVIS-Session": before["session"]["id"]}
    assert_api_error(address, "/api/save", before["rois"], 409, "当前批次已切换", stale_headers)
    assert http_json(address, "/api/state") == after


def test_import_rois_accepts_json_and_living_image_copy_and_checks_ids(loaded_editor, tmp_path):
    address, state, output = loaded_editor
    seq_id = state["sequences"][0]["seq_id"]
    http_json(address, "/api/save", state["rois"])
    saved_state = http_json(address, "/api/state")
    assert saved_state["has_saved"] and not any(item["modified"] for item in saved_state["sequences"])
    saved_path = output / "reviewed_rois.json"
    previous_save = saved_path.read_bytes()
    document = deepcopy(state["rois"])
    geometry = {"x": 11, "y": 55, "width": 10, "height": 10}
    document["sequences"][seq_id]["rois"][0].update(
        label="复核 JSON", shape="rect", geometry_px=geometry, source="reviewed",
    )
    roi_file = tmp_path / "复核 ROI.json"
    roi_file.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    imported = http_json(address, "/api/import-rois", {"path": roi_file.name})
    row = imported["rois"]["sequences"][seq_id]["rois"][0]
    assert row["label"] == "复核 JSON" and row["geometry_px"] == geometry
    assert imported["session"] == state["session"] and not imported["has_saved"]
    assert [item["modified"] for item in imported["sequences"]] == [True, False, False]
    assert http_json(address, "/api/state") == saved_state
    assert saved_path.read_bytes() == previous_save

    native = Path(http_json(address, "/api/export-living-image", imported["rois"])["path"])
    native_file, = (native / seq_id).rglob("AnalyzedClickInfo.txt")
    reviewed = native_file.read_text(encoding="utf-8-sig").replace("Label=复核 JSON;", "Label=Living Image review;")
    native_file.write_text(reviewed, encoding="utf-8-sig")
    imported = http_json(address, "/api/import-rois", {"path": str(native)})
    native_roi = imported["rois"]["sequences"][seq_id]["rois"][0]
    assert native_roi["label"] == "Living Image review" and native_roi["shape"] == "rect"
    assert native_roi["geometry_px"] == pytest.approx(geometry | {"angle_deg": 0})
    assert imported["session"] == state["session"] and not imported["has_saved"]
    assert all(item["modified"] for item in imported["sequences"])
    assert http_json(address, "/api/state") == saved_state

    document["sequences"]["wrong_SEQ"] = document["sequences"].pop(seq_id)
    roi_file.write_text(json.dumps(document), encoding="utf-8")
    assert_api_error(address, "/api/import-rois", {"path": str(roi_file)}, 400,
                     f"Missing: {seq_id}. Extra: wrong_SEQ.")
    assert_api_error(address, "/api/import-rois", {"path": str(native / seq_id)}, 400, "for PKI124_SEQ")
    assert_api_error(address, "/api/import-rois", {"path": str(tmp_path / "missing.json")}, 400, "请选择已存在的 ROI JSON")
    assert http_json(address, "/api/state") == saved_state
    assert saved_path.read_bytes() == previous_save

    http_json(address, "/api/save", imported["rois"])
    committed = http_json(address, "/api/state")
    assert committed["has_saved"]
    assert committed["rois"]["sequences"][seq_id]["rois"][0]["label"] == "Living Image review"


def test_skip_invalid_save_preserves_skipped_sequence_rois_and_allows_recompute(live_batch, tmp_path):
    result = tmp_path / "batch_result"
    cli("run-auto", "--ivis-dir", live_batch, "--output-dir", result)
    reviewed_path = result / "reviewed_rois.json"
    saved_doc = read_json(result / "rois.json")
    saved_doc["sequences"]["PKI125_SEQ"]["rois"][0]["label"] = "保留的历史ROI"
    saved_doc["sequences"]["PKI125_SEQ"]["rois"][0]["source"] = "reviewed"
    reviewed_path.write_text(json.dumps(saved_doc, ensure_ascii=False), encoding="utf-8")

    broken_lum = next((live_batch / "6h_in_vivo" / "PKI125_SEQ").rglob("luminescent.TIF"))
    backup = broken_lum.read_bytes()
    broken_lum.unlink()
    try:
        with editor("--workspace-root", tmp_path) as address:
            loaded = http_json(address, "/api/load-directory", {"path": str(result), "skip_invalid": True})
            assert loaded["session"]["skipped_seq_ids"] == ["PKI125_SEQ"]
            assert [item["seq_id"] for item in loaded["sequences"]] == ["PKI123_SEQ", "PKI124_SEQ"]
            active_doc = deepcopy(loaded["rois"])
            active_doc["sequences"]["PKI123_SEQ"]["rois"][0]["label"] = "新改的123"
            active_doc["sequences"]["PKI123_SEQ"]["rois"][0]["source"] = "reviewed"
            http_json(address, "/api/save", active_doc)
            persisted = read_json(reviewed_path)
            assert list(persisted["sequences"]) == ["PKI123_SEQ", "PKI124_SEQ", "PKI125_SEQ"]
            assert persisted["sequences"]["PKI123_SEQ"]["rois"][0]["label"] == "新改的123"
            assert persisted["sequences"]["PKI125_SEQ"]["rois"][0]["label"] == "保留的历史ROI"
            recomputed = http_json(address, "/api/recompute", {})
            assert recomputed["sequences"] == 2
    finally:
        broken_lum.write_bytes(backup)


def test_quantify_all_and_export_xlsx_use_live_rois_and_save_exact_download(loaded_editor):
    address, state, output = loaded_editor
    seq_id = state["sequences"][0]["seq_id"]
    baseline = http_json(address, "/api/quantify-all", state["rois"])
    document = deepcopy(state["rois"])
    rois = document["sequences"][seq_id]["rois"]
    rois[0].update(label="实时改动", shape="rect", geometry_px={"x": 11, "y": 55, "width": 10, "height": 10})
    report = http_json(address, "/api/quantify-all", document)
    assert [row["seq_id"] for row in report["sequence_metadata"]] == [row["seq_id"] for row in state["sequences"]]
    assert len(report["measurements"]) == 12
    first = report["measurements"][0]
    assert first["seq_id"] == seq_id and first["roi_id"] == rois[0]["id"] and first["label"] == "实时改动"
    assert first["pixel_count"] == 100 and first["area_cm2"] == pytest.approx(100 * (13.2 / 96) ** 2)
    assert first["total_re"] != baseline["measurements"][0]["total_re"]
    assert first == http_json(address, "/api/quantify", {"seq_id": seq_id, "rois": rois})["measurements"][0]
    assert [(row["timepoint"], row["n_animals"]) for row in report["group_summary"]] == [("2h", 3), ("6h", 3)]
    assert report["organ_summary"] == []
    assert [(row["seq_id"], row["code"]) for row in report["qa_notes"] if row["code"] == "repeat_shot"] == [
        ("PKI125_SEQ", "repeat_shot"),
    ]

    path = output / "tables" / "roi_measurements_export.xlsx"
    with request(address, "/api/export-xlsx", document) as response:
        payload = response.read()
        assert response.status == 200
        assert response.headers["Content-Type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        assert response.headers["Content-Disposition"] == 'attachment; filename="roi_measurements_export.xlsx"'
        assert int(response.headers["Content-Length"]) == len(payload)
        assert unquote(response.headers["X-Saved-Path"]) == str(path)
    assert payload.startswith(b"PK") and path.read_bytes() == payload
    workbook = load_workbook(BytesIO(payload), read_only=True)
    try:
        assert workbook.sheetnames == SHEETS
        assert len(workbook_rows(workbook["Sequence_Metadata"])) == 3
        live_row = workbook_rows(workbook["ROI_Measurements"])[0]
        for key in ("seq_id", "roi_id", "label", "pixel_count"):
            assert live_row[key] == first[key]
        for key in ("area_cm2", "avg_re", "total_re", "bg_subtracted_total_re"):
            assert live_row[key] == pytest.approx(first[key])
        assert len(workbook_rows(workbook["Group_Timepoint_Summary"])) == 2
        assert workbook_rows(workbook["Organ_Summary"]) == []
        assert "repeat_shot" in {row["code"] for row in workbook_rows(workbook["QA_Notes"])}
    finally:
        workbook.close()

    rois[0]["geometry_px"]["width"] = 5
    with request(address, "/api/export-xlsx", document) as response:
        assert response.read() == path.read_bytes()
    workbook = load_workbook(path, read_only=True)
    try:
        assert workbook_rows(workbook["ROI_Measurements"])[0]["pixel_count"] == 50
    finally:
        workbook.close()
    assert list(path.parent.iterdir()) == [path]
    assert not (output / "reviewed_rois.json").exists()
    assert http_json(address, "/api/state") == state


def test_reset_sequence_returns_automatic_rois_without_overwriting_saved_review(loaded_editor):
    address, state, output = loaded_editor
    seq_id = state["sequences"][0]["seq_id"]
    automatic = state["rois"]["sequences"][seq_id]["rois"]
    document = deepcopy(state["rois"])
    document["sequences"][seq_id]["rois"][0]["label"] = "手工调整"
    http_json(address, "/api/save", document)
    review = (output / "reviewed_rois.json").read_bytes()
    saved = http_json(address, "/api/state")
    assert http_json(address, "/api/reset-sequence", {"seq_id": seq_id}) == {"seq_id": seq_id, "rois": automatic}
    assert_api_error(address, "/api/reset-sequence", {"seq_id": "unknown"}, 404, "Unknown sequence ID")
    assert_api_error(address, "/api/reset-sequence", {}, 400, "seq_id must be a nonempty string")
    assert (output / "reviewed_rois.json").read_bytes() == review
    assert http_json(address, "/api/state") == saved


def test_open_output_dir_only_opens_existing_directories_in_batch(loaded_editor, tmp_path, monkeypatch):
    address, _, output = loaded_editor
    opened = []
    monkeypatch.setattr("ivisauto.web_editor.open_output_directory", opened.append)
    tables = output / "tables"
    tables.mkdir()
    outside = tmp_path / "somewhere else"
    outside.mkdir()

    assert http_json(address, "/api/open-output-dir", {}) == {"path": str(output)}
    assert http_json(address, "/api/open-output-dir", {"path": "tables"}) == {"path": str(tables)}
    for path in ("../somewhere else", str(outside)):
        assert_api_error(address, "/api/open-output-dir", {"path": path}, 400, "inside the current output directory")
    for path in ("missing", "sample_sheet.csv"):
        assert_api_error(address, "/api/open-output-dir", {"path": path}, 400, "output directory does not exist")
    assert opened == [output, tables]


class EditorHTML(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.ids = []
        self.scripts = []
        self.script_parts = None
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag == "script":
            self.script_parts = []
            self.scripts.append((attrs, self.script_parts))

    def handle_data(self, data):
        if self.script_parts is not None:
            self.script_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self.script_parts = None


@pytest.fixture
def editor_html():
    return (PROJECT / "src/ivisauto/_editor.html").read_text(encoding="utf-8")


def test_editor_html_is_self_contained_and_keeps_controls(editor_html):
    page = EditorHTML(editor_html)
    assert page.scripts and page.script_parts is None
    assert all("src" not in attributes for attributes, _ in page.scripts)
    assert "\u00b7" not in editor_html
    assert "ROI 复核" in editor_html and "导出 Living Image 复核副本" in editor_html
    assert "<canvas" in editor_html and "pointermove" in editor_html
    assert editor_html.rstrip().endswith("</body>\n</html>")
    assert len(page.ids) == len(set(page.ids))
    original_ids = """
        previous sequence next sequenceCount channelMeta timepointMeta status statusText shortcutHelp exportLivingImage
        save recompute shortcutPopover shortcutHeading stage canvas zoomOut zoomLevel zoomIn fitCanvas actualSize
        toggleLabels copyCanvas imageTitle imageMeta dragHud guide guideText cancelPolygon legendTitle legendUnit scaleMode
        gradient sliders slideMin slideMax vmin vmax autoScale colormap roiHeading roiCount copySidebar copyIcon roiList
        roiRowActions propertiesHeading selectionKind remove noSelection properties label mouse_id group organ is_background
        measurementHeading measurementLabel totalLabel totalValue totalUnit avgLabel avgValue avgUnit metrics sceneQc
    """.split()
    new_ids = """
        emptyWorkspace emptyImport openImport importDialog dataTab roiTab directoryPath roiPath preset
        browseData browseJSON browseROI inspectDirectory inspectionReport skipErrors loadDirectory importROIs
        undo redo syncReference syncFrame syncBatch resetSequence qaOnly exportMenuButton exportXlsx previewAll
        previewDialog previewTable previewFilter previewExport openStatusOutput
    """.split()
    assert set(original_ids + new_ids) <= set(page.ids)
    assert "▾" not in editor_html and "<details" not in editor_html


@pytest.mark.skipif(which("node") is None, reason="Node.js is needed for the inline editor syntax check")
def test_editor_inline_scripts_parse_with_node(editor_html):
    for _, parts in EditorHTML(editor_html).scripts:
        check = subprocess.run(["node", "--check", "-"], input="".join(parts).encode("utf-8"),
                               capture_output=True, timeout=10)
        assert check.returncode == 0, check.stderr.decode("utf-8", errors="replace")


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


@pytest.mark.skipif(os.name != "nt", reason="Windows batch launcher")
def test_root_launcher_starts_empty_or_prefills_a_dragged_raw_directory(tmp_path, make_sequence):
    launcher = tmp_path / "启动ROI微调器.bat"
    copyfile(PROJECT / launcher.name, launcher)
    source = tmp_path / "src"
    package = source / "ivisauto"
    package.mkdir(parents=True)
    copyfile(PROJECT / "src/ivisauto/_editor_launcher.bat", package / "_editor_launcher.bat")
    # Keep both real batch scripts in the test and replace the browser-launching Python entry point.
    (package / "__init__.py").touch()
    (package / "__main__.py").write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    raw = tmp_path / "原始 acquisition"
    make_sequence(raw)
    env = {**os.environ, "IVISAUTO_PYTHON": sys.executable, "PYTHONPATH": str(source)}
    for arguments, prefill in (([], None), ([str(raw)], raw)):
        process = subprocess.run(
            ["cmd.exe", "/d", "/c", launcher.name, *arguments], cwd=tmp_path, env=env,
            capture_output=True, timeout=15, encoding="utf-8",
        )
        assert process.returncode == 0, process.stdout + process.stderr
        invocation = json.loads(process.stdout)
        assert invocation[0] == "edit-rois"
        options = {key: Path(value).resolve() for key, value in zip(invocation[1::2], invocation[2::2], strict=True)}
        expected = {"--workspace-root": tmp_path}
        if prefill is not None:
            expected["--initial-path"] = prefill
        assert options == expected
    assert not (tmp_path / "results").exists()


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
