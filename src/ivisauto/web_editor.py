"""Serve the built-in Canvas editor on the local loopback interface."""

import json
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, unquote, urlsplit

from .config import AssayConfig
from .io_ivis import ensure_output_outside_inputs
from .living_image_adapter import COPY_DIRECTORY, export_living_image_copy
from .pipeline import Frame, automatic_rois, display_by_channel, run_analysis, staged_outputs, validate_document
from .plotting import color_stops, render_png
from .quantify import quantify_rois
from .roi_schema import DisplayLimits, ROISet, decode_rois, encode_rois, load_rois, parse_roi_list, save_rois


MAX_REQUEST_BYTES = 8 * 1024 * 1024


class Editor:
    def __init__(self, frames: list[Frame], config: AssayConfig, output_dir: Path, rois_path: Path | None):
        self.frames = {frame.sequence.seq_id: frame for frame in frames}
        self.inputs = [frame.sequence for frame in frames]
        self.config = config
        self.output_dir = ensure_output_outside_inputs(output_dir, self.inputs)
        self.saved_path = self.output_dir / "reviewed_rois.json"
        initial = rois_path.resolve(strict=True) if rois_path is not None else None
        if initial is None:
            initial = next(
                (path for path in (self.saved_path, self.output_dir / "rois.json") if path.is_file()), None,
            )
        self.rois = load_rois(initial) if initial else automatic_rois(frames, config)[0]
        validate_document(frames, self.rois)
        self.scales = display_by_channel(frames, self.rois, config)
        self.auto_scales = display_by_channel(frames, {}, config)
        self.color_stops = color_stops()
        self.lock = Lock()
        self.has_saved = self.saved_path.is_file() and initial == self.saved_path

    def state(self) -> dict:
        with self.lock:
            sequences = []
            for seq_id, frame in self.frames.items():
                image = frame.calibrated
                labels = frame.sequence.labels
                sequences.append({
                    "seq_id": seq_id, "timepoint": labels.timepoint, "group": labels.group, "organ": labels.organ,
                    "quantity": image.quantity, "unit": image.unit, "total_unit": image.total_unit,
                    "channel": list(self.scales).index(image.channel), "channel_values": image.channel[1:],
                    "qc": image.qc, "is_repeat": labels.is_repeat, "repeat_note": labels.repeat_note,
                    "display": vars(self.scales[image.channel]), "auto_display": vars(self.auto_scales[image.channel]),
                })
            return {"sequences": sequences, "rois": encode_rois(self.rois),
                    "color_tables": self.color_stops, "has_saved": self.has_saved}

    def render(self, seq_id: str, parameters: dict) -> bytes:
        frame = self.frames[seq_id]
        with self.lock:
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
        seq_id = body.get("seq_id")
        if not isinstance(seq_id, str) or not seq_id:
            raise ValueError("seq_id must be a nonempty string.")
        frame = self.frames[seq_id]
        with self.lock:
            grid = self.rois[seq_id]
        rois = ROISet(grid.image_width, grid.image_height, grid.fov_cm, parse_roi_list(body.get("rois")))
        return {"seq_id": seq_id, "measurements": quantify_rois(seq_id, frame.calibrated, rois)}

    def save(self, body: dict) -> dict:
        document = decode_rois(body)
        frames = list(self.frames.values())
        validate_document(frames, document)
        scales = display_by_channel(frames, document, self.config)
        with self.lock:
            ensure_output_outside_inputs(self.saved_path, self.inputs, protect_ancestors=True)
            self.output_dir.mkdir(parents=True, exist_ok=True)
            save_rois(self.saved_path, document)
            self.rois = document
            self.scales = scales
            self.has_saved = True
        return {"path": self.saved_path.name, "sequences": len(document)}

    def recompute(self) -> dict:
        with self.lock:
            if not self.has_saved:
                raise ValueError("Save the reviewed ROIs before recomputing.")
            ensure_output_outside_inputs(self.saved_path, self.inputs, protect_ancestors=True)
            document = load_rois(self.saved_path)
            output = ensure_output_outside_inputs(self.output_dir / "reviewed_run", self.inputs, protect_ancestors=True)
            audit = run_analysis(list(self.frames.values()), self.config, output, document)
        return {"path": "reviewed_run/", "sequences": audit["n_sequences"], "rois": audit["n_rois"]}

    def export_living_image(self, body: dict) -> dict:
        frames = list(self.frames.values())
        with self.lock:
            document = decode_rois(body) if body else self.rois
            validate_document(frames, document)
            scales = display_by_channel(frames, document, self.config)
            with staged_outputs(self.output_dir, self.inputs) as staging:
                export_living_image_copy(frames, document, scales, staging)
        return {"path": str(self.output_dir / COPY_DIRECTORY), "sequences": len(document)}


class _Handler(BaseHTTPRequestHandler):
    def __init__(self, editor: Editor, *args, **kwargs):
        self.editor = editor
        super().__init__(*args, **kwargs)

    def _reply(self, status: HTTPStatus, content: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", (
            "default-src 'none'; img-src 'self' blob:; connect-src 'self'; "
            "script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"
        ))
        self.end_headers()
        self.wfile.write(content)

    def _json(self, body: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
        content = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._reply(status, content, "application/json; charset=utf-8")

    def _local_request(self) -> bool:
        host = self.headers.get("Host", "")
        port = self.server.server_port
        origin = self.headers.get("Origin")
        if host not in {f"localhost:{port}", f"127.0.0.1:{port}"} or origin not in {None, f"http://{host}"}:
            self._json({"error": "Open the editor through its loopback URL."}, HTTPStatus.FORBIDDEN)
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
                self._json(self.editor.state())
            elif url.path.startswith("/api/render/"):
                seq_id = unquote(url.path.removeprefix("/api/render/"))
                content = self.editor.render(seq_id, parse_qs(url.query, keep_blank_values=True))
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
        if path not in {"/api/quantify", "/api/save", "/api/recompute", "/api/export-living-image"}:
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
            if path == "/api/quantify":
                result = self.editor.quantify(body)
            elif path == "/api/save":
                result = self.editor.save(body)
            elif path == "/api/export-living-image":
                result = self.editor.export_living_image(body)
            else:
                result = self.editor.recompute()
            self._json(result)
        except KeyError:
            self._json({"error": "Unknown sequence ID."}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            self._json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def log_message(self, format: str, *args) -> None:
        # The browser issues a new render for every display adjustment.
        pass


def create_server(frames: list[Frame], config: AssayConfig, output_dir: Path, rois_path: Path | None = None,
                  *, port: int = 0) -> ThreadingHTTPServer:
    editor = Editor(frames, config, output_dir, rois_path)
    return ThreadingHTTPServer(("127.0.0.1", port), partial(_Handler, editor))
