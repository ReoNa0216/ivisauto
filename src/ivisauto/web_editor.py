"""Serve the built-in Canvas editor on the local loopback interface."""

import json
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import uuid4

from .config import ASSAYS, AssayConfig, load_config, preset_path
from .io_ivis import Sequence, ensure_output_outside_inputs, read_sample_sheet, scan_sequences
from .living_image_adapter import COPY_DIRECTORY, export_living_image_copy, load_reviewed_rois
from .pipeline import (
    Frame, automatic_rois, display_by_channel, initialize_review_batch, inspect_sequences,
    quantify_frame, run_analysis, staged_outputs, summarize_measurements, validate_document,
)
from .plotting import color_stops, render_png
from .reporting import build_summary_workbook, sequence_metadata
from .roi_schema import DisplayLimits, ROISet, decode_rois, encode_rois, load_rois, parse_roi_list, save_rois


MAX_REQUEST_BYTES = 8 * 1024 * 1024
DEFAULT_PRESET = "in_vivo_fluorescence_dir"
PRESETS = [
    {"id": DEFAULT_PRESET, "name": "活体多鼠荧光", "description": "同帧多只动物，按鼠号提议 ROI，适用于时间序列。"},
    {"id": "ex_vivo_single_mouse_organs", "name": "离体单鼠多脏器", "description": "同一只动物的多种脏器，按两行布局识别。"},
    {"id": "ex_vivo_organ_cohort_grid", "name": "离体同脏器跨组", "description": "同一种脏器的多组样本，按列匹配分组和鼠号。"},
]
XLSX_NAME = "roi_measurements_export.xlsx"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _local_path(value: object, base: Path) -> Path:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("Provide a nonempty filesystem path.")
    return (base / Path(value.strip()).expanduser()).resolve()


def _existing_rois(output: Path) -> Path | None:
    return next((path for path in (output / "reviewed_rois.json", output / "rois.json") if path.is_file()), None)


def _detect_preset(directory: Path, sequences: list[Sequence], *, result: bool) -> str:
    if result:
        for name in ("reporting_audit.json", "preview.json", "inspect.json", "rois.json"):
            try:
                audit = json.loads((directory / name).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(audit, dict):
                assay = audit.get("assay")
                if isinstance(assay, str) and assay in ASSAYS:
                    return assay
                for preset, mode in ASSAYS.items():
                    if audit.get("mode") == mode:
                        return preset
    votes = Counter()
    for sequence in sequences:
        labels = sequence.labels
        if labels.cohort_columns or labels.organ:
            votes["ex_vivo_organ_cohort_grid"] += 1
        elif len(labels.mouse_ids) == 1 and labels.comment1.strip().isdigit():
            votes["ex_vivo_single_mouse_organs"] += 1
        else:
            votes[DEFAULT_PRESET] += 1
    return max(ASSAYS, key=lambda name: votes[name])


def browse_directory(initial_dir: Path, kind: str) -> Path | None:
    """Run Tk on its own main thread and leave the browser usable on headless hosts."""
    picker = """
import sys
from tkinter import Tk, filedialog

root = Tk()
root.withdraw()
root.attributes("-topmost", True)
try:
    if sys.argv[2] == "json":
        path = filedialog.askopenfilename(parent=root, initialdir=sys.argv[1], title="选择 ROI JSON",
                                          filetypes=[("ROI JSON", "*.json")])
    else:
        path = filedialog.askdirectory(parent=root, initialdir=sys.argv[1], title="选择目录", mustexist=True)
    print(path)
finally:
    root.destroy()
"""
    process = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-c", picker, str(initial_dir), kind],
        capture_output=True, text=True, encoding="utf-8",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if process.returncode:
        raise OSError("Native file picker is unavailable.")
    selected = process.stdout.rstrip("\r\n")
    return Path(selected) if selected else None


def open_output_directory(directory: Path) -> None:
    if os.name == "nt":
        os.startfile(directory)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(directory)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@dataclass
class DirectoryInspection:
    report: dict
    inputs: list[Sequence] = field(default_factory=list)
    frames: list[Frame] = field(default_factory=list)
    config_path: Path | None = None
    config: AssayConfig | None = None
    rois: dict[str, ROISet] | None = None
    preserved_rois: dict[str, ROISet] = field(default_factory=dict)
    has_saved: bool = False


def inspect_directory(body: dict, workspace_root: Path, config_path: Path | None) -> DirectoryInspection:
    directory = _local_path(body.get("path"), workspace_root)
    preset = body.get("preset")
    if preset not in (None, "") and (not isinstance(preset, str) or preset not in ASSAYS):
        raise ValueError("Choose one of the available presets.")
    skip = body.get("skip_invalid", False)
    if type(skip) is not bool:
        raise ValueError("skip_invalid must be true or false.")
    report = dict(
        compliant=False, kind="invalid", resolved_path=str(directory), output_dir=None,
        detected_preset=None, n_sequences=0, n_ready=0, n_errors=0, n_warnings=0, channels=[],
        blockers=[], errors=[], warnings=[], has_existing_rois=False, can_skip_errors=False,
    )
    inspection = DirectoryInspection(report)
    blockers = report["blockers"]
    if not directory.is_dir():
        blockers.append("请选择已存在的目录。")
        return inspection
    sheet = directory / "sample_sheet.csv"
    result = sheet.is_file()
    try:
        if result:
            report.update(kind="result_dir", output_dir=str(directory))
            inspection.inputs = read_sample_sheet(sheet)
        elif directory.name.casefold().endswith("_seq") or any(
            path.is_dir() for path in directory.rglob("*_SEQ", case_sensitive=False)
        ):
            report["kind"] = "raw_ivis_dir"
            inspection.inputs = scan_sequences(directory)
        else:
            blockers.append("此目录没有 sample_sheet.csv 或 *_SEQ 采集目录。")
            return inspection
    except (OSError, ValueError) as exc:
        blockers.append(str(exc))
        return inspection

    existing = _existing_rois(directory) if result else None
    detected = _detect_preset(directory, inspection.inputs, result=result)
    inspection.config_path = preset_path(preset) if preset else config_path or preset_path(detected)
    inspection.config = load_config(inspection.config_path)
    report.update(detected_preset=detected, assay=inspection.config.assay, has_existing_rois=existing is not None)
    requested_output = body.get("output_dir")
    if result:
        output = directory
    elif requested_output not in (None, ""):
        output = _local_path(requested_output, workspace_root)
    else:
        name = re.sub(r"[^\w-]+", "_", directory.name).strip("_")[:64] or "ivis"
        folder = workspace_root / "results" / f"{name}_{datetime.now():%Y%m%d_%H%M%S}"
        output = folder.resolve()
        if not output.is_relative_to(workspace_root):
            blockers.append("默认输出目录必须位于工作区内。")
    report["output_dir"] = str(output)
    if result and requested_output not in (None, "") and _local_path(requested_output, workspace_root) != output:
        blockers.append("结果目录沿用所在目录作为输出位置。")
    try:
        ensure_output_outside_inputs(output, inspection.inputs, protect_ancestors=True)
    except ValueError as exc:
        blockers.append(str(exc))
    if not result and (output.exists() or output.is_symlink()):
        blockers.append("拟输出路径已存在，请选择新的输出目录。")
    elif not result and any(parent.exists() and not parent.is_dir() for parent in output.parents):
        blockers.append("拟输出路径的上级路径须为目录。")

    checked = inspect_sequences(inspection.inputs, inspection.config, ready_frames=inspection.frames)
    errors = checked["errors"]
    warnings = [item for item in checked["qa_notes"] if item["severity"] != "info"]
    channel_counts = Counter((row["quantity"], row["unit"], row["excitation_nm"], row["emission_nm"])
                             for row in checked["sequences"])
    report.update(
        n_sequences=checked["n_sequences"], n_ready=checked["n_ready"], n_errors=len(errors),
        n_warnings=len(warnings), errors=errors, warnings=warnings,
        channels=[dict(quantity=quantity, unit=unit, excitation_nm=ex, emission_nm=em, n_sequences=count)
                  for (quantity, unit, ex, em), count in channel_counts.items()],
    )
    if not inspection.frames:
        blockers.append("没有可载入的序列。")
    if existing and inspection.frames:
        try:
            document = load_reviewed_rois(existing, inspection.frames)
            # A saved result can still include ROI grids from sequences explicitly skipped at re-open.
            failed_ids = {item["seq_id"] for item in errors}
            filtered = {key: value for key, value in document.items() if key not in failed_ids}
            preserved = {key: value for key, value in document.items() if key in failed_ids}
            validate_document(inspection.frames, filtered)
            display_by_channel(inspection.frames, filtered, inspection.config)
            inspection.rois = filtered
            inspection.preserved_rois = preserved
            inspection.has_saved = existing.name == "reviewed_rois.json" and filtered.keys() == document.keys()
        except (OSError, ValueError) as exc:
            blockers.append(f"{existing.name} 体检失败：{exc}")
    report.update(can_skip_errors=bool(errors and not blockers), compliant=not blockers and (not errors or skip))
    return inspection


class Editor:
    def __init__(self, frames: list[Frame], config: AssayConfig, output_dir: Path, inputs: list[Sequence],
                 rois: dict[str, ROISet] | None = None, *, has_saved: bool = False,
                 preserved_rois: dict[str, ROISet] | None = None):
        self.frames = {frame.sequence.seq_id: frame for frame in frames}
        self.inputs = inputs
        self.config = config
        self.output_dir = ensure_output_outside_inputs(output_dir, inputs)
        self.session_id = uuid4().hex
        self.rois, self.hints = automatic_rois(frames, config) if rois is None else (rois, {})
        self.preserved_rois = dict(preserved_rois or {})
        self.has_saved = has_saved
        self.scales = display_by_channel(frames, self.rois, config)
        self.auto_scales = display_by_channel(frames, {}, config)

    def output_path(self, name: str) -> Path:
        candidate = ensure_output_outside_inputs(self.output_dir / name, self.inputs, protect_ancestors=True)
        if not candidate.is_relative_to(self.output_dir):
            raise ValueError("Choose a path inside the current output directory.")
        return candidate

    def state(
        self, rois: dict[str, ROISet] | None = None, scales: dict | None = None, *, has_saved: bool | None = None,
    ) -> dict:
        active_rois = self.rois if rois is None else rois
        active_scales = self.scales if scales is None else scales
        saved_flag = self.has_saved if has_saved is None else has_saved
        sequences = []
        for seq_id, frame in self.frames.items():
            image = frame.calibrated
            labels = frame.sequence.labels
            _, notes = self.frame_report(frame, active_rois[seq_id])
            sequences.append({
                "seq_id": seq_id, "timepoint": labels.timepoint, "group": labels.group, "organ": labels.organ,
                "quantity": image.quantity, "unit": image.unit, "total_unit": image.total_unit,
                "channel": list(active_scales).index(image.channel), "channel_values": image.channel[1:],
                "qc": image.qc, "is_repeat": labels.is_repeat, "repeat_note": labels.repeat_note,
                "display": vars(active_scales[image.channel]), "auto_display": vars(self.auto_scales[image.channel]),
                "modified": any(roi.source != "auto" for roi in active_rois[seq_id].rois),
                "qa_flags": self.qa_flags(notes),
            })
        return {
            "loaded": True, "sequences": sequences, "rois": encode_rois(active_rois), "has_saved": saved_flag,
            "session": {
                "id": self.session_id, "output_dir": str(self.output_dir), "assay": self.config.assay,
                "mode": self.config.mode,
                "skipped_seq_ids": [item.seq_id for item in self.inputs if item.seq_id not in self.frames],
            },
        }

    @staticmethod
    def qa_flags(notes: list[dict]) -> list[dict]:
        return [note for note in notes if note["severity"] != "info"]

    def frame(self, body: dict) -> Frame:
        seq_id = body.get("seq_id")
        if not isinstance(seq_id, str) or not seq_id:
            raise ValueError("seq_id must be a nonempty string.")
        return self.frames[seq_id]

    def render(self, seq_id: str, parameters: dict) -> bytes:
        frame = self.frames[seq_id]
        defaults = self.scales[frame.calibrated.channel]
        scale_values = vars(defaults).copy()
        view, = parameters.get("view", ["overlay"])
        for name in scale_values:
            if name in parameters:
                value, = parameters[name]
                scale_values[name] = value if name == "colormap" else float(value)
        display = DisplayLimits.from_dict(scale_values)
        return render_png(frame, display, self.config.plotting, view)

    def quantify(self, body: dict) -> dict:
        frame = self.frame(body)
        seq_id = frame.sequence.seq_id
        grid = self.rois[seq_id]
        rois = ROISet(grid.image_width, grid.image_height, grid.fov_cm, parse_roi_list(body.get("rois")))
        rows, notes = self.frame_report(frame, rois)
        return {"seq_id": seq_id, "measurements": rows, "qa_flags": self.qa_flags(notes)}

    def frame_report(self, frame: Frame, rois: ROISet) -> tuple[list[dict], list[dict]]:
        seq_id = frame.sequence.seq_id
        hints = self.hints.get(seq_id) if rois.rois == self.rois[seq_id].rois else None
        return quantify_frame(frame, rois, self.config, hints)

    def quantify_all(self, body: dict) -> dict:
        document = decode_rois(body)
        validate_document(list(self.frames.values()), document)
        metadata, measurements, notes = [], [], []
        for seq_id, frame in self.frames.items():
            metadata.append(sequence_metadata(frame.sequence, frame.calibrated))
            rows, frame_notes = self.frame_report(frame, document[seq_id])
            measurements.extend(rows)
            notes.extend(frame_notes)
        repeats = {seq_id for seq_id, frame in self.frames.items() if frame.sequence.labels.is_repeat}
        _, live, organs = summarize_measurements(measurements, repeats, self.config)
        return dict(sequence_metadata=metadata, measurements=measurements, group_summary=live,
                    organ_summary=organs, qa_notes=notes)

    def save(self, body: dict) -> dict:
        document = decode_rois(body)
        frames = list(self.frames.values())
        validate_document(frames, document)
        scales = display_by_channel(frames, document, self.config)
        path = self.output_path("reviewed_rois.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        combined = {**self.preserved_rois, **document}
        ordered = {item.seq_id: combined[item.seq_id] for item in self.inputs if item.seq_id in combined}
        save_rois(path, {**ordered, **combined})
        self.hints = {key: hints for key, hints in self.hints.items() if document[key].rois == self.rois[key].rois}
        self.rois, self.scales = document, scales
        self.has_saved = True
        return {"path": path.name, "sequences": len(document)}

    def recompute(self) -> dict:
        if not self.has_saved:
            raise ValueError("Save the reviewed ROIs before recomputing.")
        document = load_rois(self.output_path("reviewed_rois.json"))
        active = {seq_id: document[seq_id] for seq_id in self.frames if seq_id in document}
        output = self.output_path("reviewed_run")
        audit = run_analysis(list(self.frames.values()), self.config, output, active)
        return {"path": "reviewed_run/", "sequences": audit["n_sequences"], "rois": audit["n_rois"]}

    def export_living_image(self, body: dict) -> dict:
        frames = list(self.frames.values())
        document = decode_rois(body) if body else self.rois
        validate_document(frames, document)
        scales = display_by_channel(frames, document, self.config)
        self.output_path(COPY_DIRECTORY)
        with staged_outputs(self.output_dir, self.inputs) as staging:
            export_living_image_copy(frames, document, scales, staging)
        return {"path": str(self.output_dir / COPY_DIRECTORY), "sequences": len(document)}

    def export_xlsx(self, body: dict) -> Path:
        report = self.quantify_all(body)
        workbook = build_summary_workbook(report["sequence_metadata"], report["measurements"], report["group_summary"],
                                          report["organ_summary"], report["qa_notes"])
        path = self.output_path(f"tables/{XLSX_NAME}")
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, prefix=".ivisauto-xlsx-", delete=False) as handle:
            temporary = Path(handle.name)
        try:
            workbook.save(temporary)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return path

    def reset_sequence(self, body: dict) -> dict:
        frame = self.frame(body)
        document, _ = automatic_rois([frame], self.config)
        seq_id = frame.sequence.seq_id
        return {"seq_id": seq_id, "rois": encode_rois(document)["sequences"][seq_id]["rois"]}

    def open_output_dir(self, body: dict) -> dict:
        path = body.get("path", ".")
        if not isinstance(path, str) or not path.strip() or "\0" in path:
            raise ValueError("Provide a directory path.")
        directory = self.output_path(path)
        if not directory.is_dir():
            raise ValueError("The output directory does not exist.")
        open_output_directory(directory)
        return {"path": str(directory)}


class Workspace:
    def __init__(self, workspace_root: Path | None, initial_path: Path | None, config_path: Path | None):
        self.root = (workspace_root if workspace_root is not None else Path.cwd()).expanduser().resolve()
        self.initial_path = (self.root / initial_path.expanduser()).resolve() if initial_path is not None else None
        self.config_path = config_path.resolve() if config_path is not None else None
        self.editor: Editor | None = None
        self.color_tables = color_stops()
        self.lock = Lock()
        self.picker_lock = Lock()

    def state(self) -> dict:
        state = self.editor.state() if self.editor is not None else {
            "loaded": False, "sequences": [], "rois": encode_rois({}), "has_saved": False, "session": None,
        }
        return {**self.state_fields(), **state}

    def state_fields(self) -> dict:
        return {
            "presets": PRESETS, "color_tables": self.color_tables, "workspace_root": str(self.root),
            "initial_path": str(self.initial_path) if self.initial_path is not None else None,
        }

    def browse(self, body: dict) -> dict:
        kind = body.get("kind", "directory")
        if kind not in ("directory", "json"):
            raise ValueError("Choose a directory or a JSON file.")
        value = body.get("path")
        initial = _local_path(value, self.root) if value else self.initial_path or self.root
        if initial.is_file():
            initial = initial.parent
        try:
            with self.picker_lock:
                path = browse_directory(initial if initial.is_dir() else self.root, kind)
        except OSError:
            return {"path": None, "cancelled": False, "available": False}
        return {"path": str(path) if path else None, "cancelled": path is None, "available": True}

    def inspect(self, body: dict) -> dict:
        return inspect_directory(body, self.root, self.config_path).report

    def load(self, body: dict) -> dict:
        inspection = inspect_directory(body, self.root, self.config_path)
        report = inspection.report
        if not report["compliant"]:
            reasons = report["blockers"] or [item["error"] for item in report["errors"]]
            raise ValueError("\n".join(reasons))
        output = Path(report["output_dir"])
        editor = Editor(inspection.frames, inspection.config, output, inspection.inputs,
                        inspection.rois, has_saved=inspection.has_saved,
                        preserved_rois=inspection.preserved_rois)
        state = editor.state()
        if report["kind"] == "raw_ivis_dir":
            initialize_review_batch(output, inspection.inputs, inspection.frames, editor.rois,
                                    inspection.config, inspection.config_path)
        self.editor = editor
        return {**self.state_fields(), **state}

    def import_rois(self, body: dict) -> dict:
        editor = self.require_editor()
        path = _local_path(body.get("path"), self.root)
        if not path.exists():
            raise ValueError("请选择已存在的 ROI JSON 或 Living Image 复核副本目录。")
        frames = list(editor.frames.values())
        document = load_reviewed_rois(path, frames)
        validate_document(frames, document)
        scales = display_by_channel(frames, document, editor.config)
        return {**self.state_fields(), **editor.state(document, scales, has_saved=False)}

    def require_editor(self) -> Editor:
        if self.editor is None:
            raise ValueError("Load an IVIS directory first.")
        return self.editor


EDITOR_POSTS = {
    "/api/quantify": "quantify",
    "/api/save": "save",
    "/api/export-living-image": "export_living_image",
    "/api/quantify-all": "quantify_all",
    "/api/reset-sequence": "reset_sequence",
    "/api/open-output-dir": "open_output_dir",
}
WORKSPACE_POSTS = {
    "/api/inspect-directory": "inspect",
    "/api/load-directory": "load",
    "/api/import-rois": "import_rois",
}


class _Handler(BaseHTTPRequestHandler):
    def __init__(self, workspace: Workspace, *args, **kwargs):
        self.workspace = workspace
        super().__init__(*args, **kwargs)

    def _headers(self, status: HTTPStatus, size: int, content_type: str, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", (
            "default-src 'none'; img-src 'self' blob:; connect-src 'self'; "
            "script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"
        ))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()

    def _reply(self, status: HTTPStatus, content: bytes, content_type: str) -> None:
        self._headers(status, len(content), content_type)
        self.wfile.write(content)

    def _json(self, body: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
        content = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._reply(status, content, "application/json; charset=utf-8")

    def _local_request(self) -> bool:
        hosts = self.headers.get_all("Host", [])
        port = self.server.server_port
        origins = self.headers.get_all("Origin", [])
        if (self.client_address[0] != "127.0.0.1" or len(hosts) != 1
                or hosts[0] not in {f"localhost:{port}", f"127.0.0.1:{port}"}
                or (origins and origins != [f"http://{hosts[0]}"])):
            self._json({"error": "Open the editor through its loopback URL."}, HTTPStatus.FORBIDDEN)
            return False
        return True

    def _current_session(self) -> bool:
        token = self.headers.get("X-IVIS-Session")
        editor = self.workspace.editor
        if token is not None and (editor is None or token != editor.session_id):
            self._json({"error": "当前批次已切换，请刷新工作台。"}, HTTPStatus.CONFLICT)
            return False
        return True

    def do_GET(self) -> None:
        if not self._local_request():
            return
        try:
            url = urlsplit(self.path)
            if url.path == "/":
                html = files("ivisauto").joinpath("_editor.html").read_bytes()
                self._reply(HTTPStatus.OK, html, "text/html; charset=utf-8")
            elif url.path == "/api/state":
                with self.workspace.lock:
                    state = self.workspace.state()
                self._json(state)
            elif url.path.startswith("/api/render/"):
                seq_id = unquote(url.path.removeprefix("/api/render/"))
                with self.workspace.lock:
                    if not self._current_session():
                        return
                    editor = self.workspace.require_editor()
                content = editor.render(seq_id, parse_qs(url.query, keep_blank_values=True))
                self._reply(HTTPStatus.OK, content, "image/png")
            else:
                self._json({"error": "Unknown route."}, HTTPStatus.NOT_FOUND)
        except KeyError:
            self._json({"error": "Unknown sequence ID."}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self) -> None:
        if not self._local_request():
            return
        path = urlsplit(self.path).path
        if (path not in EDITOR_POSTS and path not in WORKSPACE_POSTS
                and path not in {"/api/browse-directory", "/api/recompute", "/api/export-xlsx"}):
            self._json({"error": "Unknown route."}, HTTPStatus.NOT_FOUND)
            return
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            self._json({"error": "Send a JSON request body."}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_REQUEST_BYTES:
                raise ValueError("Missing JSON body or request size exceeds 8 MiB.")
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
            if path == "/api/browse-directory":
                result = self.workspace.browse(body)
            else:
                with self.workspace.lock:
                    if not self._current_session():
                        return
                    if path in WORKSPACE_POSTS:
                        result = getattr(self.workspace, WORKSPACE_POSTS[path])(body)
                    else:
                        editor = self.workspace.require_editor()
                        if path == "/api/export-xlsx":
                            self._send_xlsx(editor.export_xlsx(body))
                            return
                        if path == "/api/recompute":
                            result = editor.recompute()
                        else:
                            result = getattr(editor, EDITOR_POSTS[path])(body)
            self._json(result)
        except KeyError:
            self._json({"error": "Unknown sequence ID."}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            self._json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _send_xlsx(self, path: Path) -> None:
        with path.open("rb") as handle:
            self._headers(HTTPStatus.OK, os.fstat(handle.fileno()).st_size, XLSX_TYPE, **{
                "Content-Disposition": f'attachment; filename="{XLSX_NAME}"',
                "X-Saved-Path": quote(str(path)),
            })
            copyfileobj(handle, self.wfile)

    def log_message(self, format: str, *args) -> None:
        # The browser issues a new render for every display adjustment.
        pass


def create_server(
    frames: list[Frame] | None = None, config: AssayConfig | None = None, output_dir: Path | None = None,
    rois_path: Path | None = None, *, port: int = 0, workspace_root: Path | None = None,
    initial_path: Path | None = None, config_path: Path | None = None,
) -> ThreadingHTTPServer:
    workspace = Workspace(workspace_root, initial_path, config_path)
    if frames is not None:
        if not frames or config is None or output_dir is None:
            raise ValueError("Opening a batch requires frames, a configuration, and an output directory.")
        inputs = [frame.sequence for frame in frames]
        output = ensure_output_outside_inputs(output_dir, inputs)
        initial = rois_path.resolve(strict=True) if rois_path is not None else _existing_rois(output)
        document = load_reviewed_rois(initial, frames) if initial is not None else None
        if document is not None:
            validate_document(frames, document)
        workspace.editor = Editor(frames, config, output, inputs, document,
                                  has_saved=initial == output / "reviewed_rois.json")
    return ThreadingHTTPServer(("127.0.0.1", port), partial(_Handler, workspace))
