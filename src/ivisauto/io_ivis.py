"""Read IVIS acquisitions and round-trip the sample sheet without writing to them."""

import csv
import json
import locale
import re
from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Iterable

import numpy as np
from PIL import Image


LUM_SECTION = "luminescent image"
REFERENCE_SECTION = "fluorescent reference image"
CAMERA_SECTION = "camera system info"
GRAPH_SECTION = "graph controls"
LABEL_SECTION = "user label name set"
KNOWN_ORGANS = {"liver", "lung", "heart", "spleen", "kidney"}
LABEL_FIELDS = {
    "user": "user", "group": "group", "experiment": "experiment",
    "comment1": "comment1", "comment2": "comment2", "timepoint": "time point",
}
SHEET_FIELDS = (
    "seq_id", "batch_dir", "sequence_dir", "click_dir", *LABEL_FIELDS, "mouse_ids",
    "cohort_columns", "organ", "is_repeat", "repeat_note",
)
Sections = dict[str, dict[str, str]]


@dataclass(frozen=True)
class Labels:
    user: str = ""
    group: str = ""
    experiment: str = ""
    comment1: str = ""
    comment2: str = ""
    timepoint: str = ""
    mouse_ids: tuple[str, ...] = ()
    cohort_columns: tuple[tuple[str, tuple[str, ...]], ...] = ()
    organ: str = ""
    is_repeat: bool = False
    repeat_note: str = ""


@dataclass(frozen=True)
class Sequence:
    seq_id: str
    batch_dir: Path
    sequence_dir: Path
    click_dir: Path
    labels: Labels
    info: Sections
    sequence_info: Sections
    sequence_png: Path | None

    def file(self, name: str) -> Path | None:
        return find_file(self.click_dir, name)


def find_file(directory: Path, name: str) -> Path | None:
    direct = directory / name
    if direct.is_file():
        return direct
    return next(
        (path for path in directory.iterdir() if path.name.casefold() == name.casefold() and path.is_file()),
        None,
    )


def decode_metadata_text(content: bytes) -> tuple[str, str]:
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16-be" if content.startswith(b"\xfe\xff") else "utf-16-le"
        return content.decode(encoding), encoding
    if b"\x00" in content[:80]:
        encoding = "utf-16-be" if content.startswith(b"\x00") else "utf-16-le"
        return content.decode(encoding), encoding
    if content.startswith(b"\xef\xbb\xbf"):
        return content.decode("utf-8-sig"), "utf-8-sig"
    for encoding in dict.fromkeys(("utf-8", locale.getencoding(), "cp1252")):
        try:
            return content.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise ValueError("Unable to decode IVIS metadata.")


def _key(value: str) -> str:
    return " ".join(value.strip().casefold().split())


def parse_metadata(path: Path) -> Sections:
    sections: Sections = {"": {}}
    current = ""
    try:
        content, _ = decode_metadata_text(path.read_bytes())
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    for line in content.removeprefix("\ufeff").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("***"):
            section_name, _, _ = line[3:].partition(":")
            current = _key(section_name)
            sections.setdefault(current, {})
            continue
        key, delimiter, value = line.partition(":")
        if delimiter and key.strip():
            sections[current][_key(key)] = value.strip()
    return sections


def parse_labels(fields: dict[str, str], folder_timepoint: str = "") -> Labels:
    values = {name: fields.get(key, "") for name, key in LABEL_FIELDS.items()}
    raw_tp = values["timepoint"].strip()
    if folder_timepoint and (not raw_tp or re.fullmatch(r"\d+", raw_tp)):
        values["timepoint"] = folder_timepoint
    else:
        values["timepoint"] = raw_tp or folder_timepoint
    comment = values["comment1"]
    group = values["group"]
    mouse_ids = ()
    cohort_columns = ()
    organ = group.title() if group.casefold() in KNOWN_ORGANS else ""
    live_match = re.search(r"\bL\s*-\s*((?:\d+\s*,\s*)*\d+)", comment, re.IGNORECASE)
    if live_match:
        mouse_ids = tuple(item.strip() for item in live_match[1].split(","))
    elif re.fullmatch(r"\d+", comment):
        mouse_ids = (comment,)
    elif organ and comment:
        columns = [
            re.fullmatch(r"\s*(.+?)\s*-\s*((?:\d+\s*,\s*)*\d+)\s*", part)
            for part in comment.split("+")
        ]
        if all(columns):
            cohort_columns = tuple(
                (column[1], tuple(item.strip() for item in column[2].split(",")))
                for column in columns
            )
    repeats = re.findall(r"\bR\d+\b", " ".join((comment, values["comment2"])), re.IGNORECASE)
    repeat_note = ", ".join(dict.fromkeys(item.upper() for item in repeats))
    return Labels(**values, mouse_ids=mouse_ids, cohort_columns=cohort_columns, organ=organ,
                  is_repeat=bool(repeat_note), repeat_note=repeat_note)


def natural_key(value: str) -> tuple:
    return tuple(int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", value))


def _folder_timepoint(sequence_dir: Path) -> str:
    for folder in sequence_dir.parents:
        match = re.match(r"^(\d+(?:\.\d+)?\s*(?:min|[hdm]))\b", folder.name.replace("_", " "), re.IGNORECASE)
        if match:
            return match[1]
    return ""


def _load_sequence(seq_id: str, batch: Path, directory: Path, click: Path) -> Sequence:
    raw_file = find_file(click, "ClickInfo.txt")
    analyzed_file = find_file(click, "AnalyzedClickInfo.txt")
    raw = parse_metadata(raw_file) if raw_file else {}
    analyzed = parse_metadata(analyzed_file) if analyzed_file else {}
    info = {}
    for section in raw.keys() | analyzed.keys():
        raw_values = raw.get(section, {})
        analyzed_values = analyzed.get(section, {})
        if section in {LABEL_SECTION, GRAPH_SECTION}:
            values = raw_values | {key: value for key, value in analyzed_values.items() if value}
        else:
            values = analyzed_values | {key: value for key, value in raw_values.items() if value}
        info[section] = values
    sequence_file = find_file(directory, "SequenceInfo.txt")
    labels = parse_labels(info.get(LABEL_SECTION, {}), _folder_timepoint(directory))
    return Sequence(
        seq_id, batch, directory, click, labels, info,
        parse_metadata(sequence_file) if sequence_file else {},
        find_file(directory, f"{directory.name}.PNG"),
    )


def scan_sequences(root: Path) -> list[Sequence]:
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"IVIS input must be a directory: {root}")
    directories = [root] if root.name.casefold().endswith("_seq") else [
        path for path in root.rglob("*_SEQ", case_sensitive=False) if path.is_dir()
    ]
    found = []
    for directory in sorted(directories, key=lambda path: natural_key(str(path))):
        clicks = sorted(
            (child for child in directory.iterdir() if child.is_dir() and (
                re.search(r"_\d{3}$", child.name) or find_file(child, "ClickInfo.txt")
                or find_file(child, "luminescent.TIF")
            )), key=lambda path: natural_key(path.name),
        )
        if len(clicks) <= 1:
            found.append((directory.name, directory, clicks[0] if clicks else directory))
        else:
            found.extend((f"{directory.name}__{click.name}", directory, click) for click in clicks)
    if not found:
        raise ValueError(f"No *_SEQ directories found under {root}.")
    frequencies = Counter(seq_id for seq_id, _, _ in found)
    sequences = []
    for seq_id, directory, click in found:
        if frequencies[seq_id] > 1:
            part = click.relative_to(root).as_posix().encode("utf-8")
            seq_id = f"{seq_id}__{sha256(part).hexdigest()[:10]}"
        sequences.append(_load_sequence(seq_id, root, directory, click))
    return sequences


def _sheet_record(sequence: Sequence) -> dict:
    labels = sequence.labels
    return {
        "seq_id": sequence.seq_id, "batch_dir": str(sequence.batch_dir),
        "sequence_dir": str(sequence.sequence_dir), "click_dir": str(sequence.click_dir),
        **{field: getattr(labels, field) for field in LABEL_FIELDS},
        "mouse_ids": json.dumps(labels.mouse_ids, ensure_ascii=False),
        "cohort_columns": json.dumps(labels.cohort_columns, ensure_ascii=False),
        "organ": labels.organ, "is_repeat": str(labels.is_repeat).lower(),
        "repeat_note": labels.repeat_note,
    }


def write_sample_sheet(path: Path, sequences: Iterable[Sequence]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, SHEET_FIELDS)
        writer.writeheader()
        writer.writerows(_sheet_record(sequence) for sequence in sequences)


def _sheet_labels(row: dict, metadata: Labels) -> Labels:
    names = {
        LABEL_FIELDS[key]: row.get(key, getattr(metadata, key)).strip()
        for key in LABEL_FIELDS
    }
    labels = parse_labels(names)
    ids = json.loads(row["mouse_ids"]) if row.get("mouse_ids") else list(labels.mouse_ids)
    columns = json.loads(row["cohort_columns"]) if row.get("cohort_columns") else [
        [group, list(mice)] for group, mice in labels.cohort_columns
    ]
    if not isinstance(ids, list) or any(not isinstance(item, str) or not item for item in ids):
        raise ValueError("mouse_ids must be a JSON array of mouse ID strings.")
    if not isinstance(columns, list) or any(
        not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str)
        or not pair[0] or not isinstance(pair[1], list) or not pair[1]
        or any(not isinstance(mouse, str) or not mouse for mouse in pair[1])
        for pair in columns
    ):
        raise ValueError("cohort_columns must be a JSON array of [group, [mouse IDs]] pairs.")
    repeat = row.get("is_repeat", "").strip().casefold()
    if repeat and repeat not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError("is_repeat must be true or false.")
    return Labels(
        **{key: getattr(labels, key) for key in LABEL_FIELDS}, mouse_ids=tuple(ids),
        cohort_columns=tuple((group, tuple(mice)) for group, mice in columns),
        organ=row.get("organ", labels.organ).strip(),
        is_repeat=repeat in {"true", "1", "yes"} if repeat else labels.is_repeat,
        repeat_note=row.get("repeat_note", labels.repeat_note).strip(),
    )


def read_sample_sheet(path: Path) -> list[Sequence]:
    sequences = []
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not {"seq_id", "click_dir"}.issubset(reader.fieldnames or ()):
            raise ValueError("Sample sheet requires seq_id and click_dir columns.")
        for row in reader:
            if not any(row.values()):
                continue
            try:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError("Wrong number of CSV fields.")
                seq_id = row["seq_id"].strip()
                if not seq_id or seq_id in seen or not row["click_dir"].strip():
                    raise ValueError("Each row requires a unique seq_id and a click_dir.")
                click = (path.parent / row["click_dir"]).resolve(strict=True)
                directory = (path.parent / row["sequence_dir"]).resolve(strict=True) if row.get(
                    "sequence_dir"
                ) else click.parent
                batch = (path.parent / row["batch_dir"]).resolve(strict=True) if row.get(
                    "batch_dir"
                ) else directory
                if not click.is_dir() or not directory.is_dir() or not batch.is_dir():
                    raise ValueError("click_dir, sequence_dir, and batch_dir must be directories.")
                sequence = _load_sequence(seq_id, batch, directory, click)
                sequences.append(replace(sequence, labels=_sheet_labels(row, sequence.labels)))
                seen.add(seq_id)
            except (OSError, ValueError) as exc:
                raise ValueError(f"{path}, line {reader.line_num}: {exc}") from exc
    if not sequences:
        raise ValueError(f"No acquisition rows found in {path}.")
    return sequences


def read_tiff(path: Path) -> np.ndarray:
    with Image.open(path) as image:
        values = np.asarray(image)
    if values.ndim != 2 or values.dtype.kind not in "ui" or not values.size:
        raise ValueError(f"Expected a nonempty, single-channel integer TIFF: {path}")
    if values.min() < 0 or values.max() > 65535:
        raise ValueError(f"TIFF is outside the unsigned 16-bit range: {path}")
    return values.astype(np.uint16, copy=False)


def ensure_output_outside_inputs(path: Path, sequences: Iterable[Sequence], *, protect_ancestors: bool = False) -> Path:
    """Resolve directory links before allowing a write beside the input acquisitions."""
    output = path.resolve()
    for sequence in sequences:
        raw_roots = {sequence.batch_dir, sequence.sequence_dir.resolve(), sequence.click_dir.resolve()}
        for source in tuple(raw_roots):
            raw_roots.update(parent for parent in (source, *source.parents) if parent.name.casefold() == "data")
        if any(output.is_relative_to(source) or (protect_ancestors and source.is_relative_to(output))
               for source in raw_roots):
            raise ValueError(f"Output must be outside the raw IVIS directories: {output}")
    return output
