"""Small read-only observations, never publication or scientific verdicts."""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import warnings

from .image_view_service import _bounded_read, _image_path, MAX_FILE_BYTES, MAX_PIXELS

MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_RESULT = 7600
PATHS = {"type": "array", "minItems": 1, "maxItems": 6,
         "items": {"type": "string", "minLength": 1, "maxLength": 512}}
INSPECT = {
    "description": "Read project text files together. Returns line-numbered excerpts around literal keywords, "
                   "headers and line counts. Use read_file for exact ranges or Specialist skills.",
    "parameters": {"type": "object", "required": ["paths"], "additionalProperties": False,
                   "properties": {"paths": PATHS, "focus": {"type": "array", "maxItems": 8,
                       "items": {"type": "string", "minLength": 1, "maxLength": 80}},
                       "explanation": {"type": "string"}}},
}
CHECK = {
    "description": "Check existing raster, PDF, CSV/TSV and JSON files in one read-only call. "
                   "Checks structure, not appearance or correctness. Pass exact project paths. No re-execution.",
    "parameters": {"type": "object", "required": ["paths"], "additionalProperties": False,
                   "properties": {"paths": PATHS, "explanation": {"type": "string"}}},
}


def _excerpts(raw: bytes, focus: list[str], budget: int):
    if b"\x00" in raw:
        raise ValueError("Binary data; choose a text file")
    # A size cap can cut through a UTF-8 sequence. Never report a partial
    # final line as exact, nor pretend a partial scan covered the entire file.
    partial = len(raw) > MAX_TEXT_BYTES
    text = raw[:MAX_TEXT_BYTES]
    if partial:
        text = text.rpartition(b"\n")[0]
    lines = text.decode("utf-8-sig").splitlines()
    found = {}
    for word in focus:
        lower = word.casefold()
        match = next((i for i, line in enumerate(lines) if lower in line.casefold()), None)
        if match is not None:
            found[word] = match
    picks = list(found.values())
    if focus:
        picks += [0] + [i + d for i in found.values() for d in (1, -1)]
    else:
        picks += [0, 1, 2, len(lines) - 1]
    picks.extend(range(min(60, len(lines))))
    result = {"scanned_lines": len(lines), "scan_partial": partial, "excerpts": []}
    remaining = budget
    selected = {}
    shortened = False
    for i in dict.fromkeys(picks):
        if i < 0 or i >= len(lines) or remaining < 28:
            continue
        line = lines[i]
        length = min(remaining - 20, 360)
        start = 0
        if len(line) > length:
            position = next((line.casefold().find(word.casefold()) for word, pos in found.items() if pos == i), 0)
            start = max(0, min(position - 48, len(line) - length))
        excerpt = ("…" if start else "") + line[start:start + length] + ("…" if len(line) > start + length else "")
        shortened |= start != 0 or len(line) > length
        selected[i] = f"{i+1}: {excerpt}"
        remaining -= len(json.dumps(selected[i], ensure_ascii=False)) + 2
    # Keep keyword hits first: trimming the serialized response must discard
    # low-priority context, not a hit far down the source file.
    result["excerpts"] = list(selected.values())
    result["excerpted"] = partial or shortened or len(selected) < len(lines)
    if partial:
        result["next_line"] = len(lines) + 1
    return result


def _table(raw: bytes, suffix: str):
    if b"\x00" in raw:
        raise ValueError("NUL byte in table; confirm the file encoding")
    with io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, delimiter="," if suffix == ".csv" else "\t", strict=True)
        header = next(reader, [])
        if not header or not any(name.strip() for name in header):
            raise ValueError("Missing column header")
        rows = 0
        for row in reader:
            if not row:
                continue
            if len(row) != len(header):
                raise ValueError(f"Line {reader.line_num}: {len(row)} fields, expected {len(header)}; check delimiter/quoting")
            rows += 1
        return {"rows": rows, "columns": len(header), "header": [s[:60] for s in header[:6]],
                "header_only": not rows}


def _validate(raw: bytes, suffix: str):
    if not raw:
        raise ValueError("Empty file")
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Over 25 MiB; use a streaming check inside the Specialist environment")
    if suffix in (".tsv", ".csv"):
        return _table(raw, suffix)
    if suffix == ".json":
        def reject_constant(value):
            raise ValueError("Invalid JSON constant: " + value)
        value = json.loads(raw, parse_constant=reject_constant)
        return {"json_type": type(value).__name__}
    if suffix == ".pdf":
        if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-4096:]:
            raise ValueError("Missing PDF signature or end marker; confirm the PDF writer was closed")
        import fitz
        with fitz.open(stream=raw, filetype="pdf") as pdf:
            if pdf.needs_pass or not pdf.page_count or pdf.is_repaired:
                raise ValueError("Encrypted, empty or damaged PDF; re-export and close the writer")
            page = pdf[0]
            return {"pages": pdf.page_count, "first_page_points": [round(page.rect.width, 2), round(page.rect.height, 2)]}
    from PIL import Image
    expected = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF",
                ".webp": "WEBP", ".bmp": "BMP", ".gif": "GIF"}.get(suffix)
    if not expected:
        raise ValueError("Unsupported format; use a format-specific check in the Specialist environment")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != expected:
                raise ValueError(f"Expected {expected}, found {image.format}")
            if image.width * image.height > MAX_PIXELS:
                raise ValueError("Image exceeds 40 megapixels; inspect with a bounded image reader")
            result = {"format": image.format, "pixels": list(image.size)}
            image.verify()
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
    return result


def inspect_batch(ctx, args, *, check=False, reader=None):
    paths = args.get("paths")
    terms = args.get("focus", [])
    if not isinstance(paths, list) or not 1 <= len(paths) <= 6 or any(
            not isinstance(p, str) or not 1 <= len(p) <= 512 for p in paths):
        raise ValueError("Specify 1–6 project file paths (up to 512 characters each)")
    if not isinstance(terms, list) or len(terms) > 8 or any(
            not isinstance(t, str) or not 1 <= len(t) <= 80 for t in terms):
        raise ValueError("Use up to eight short literal terms")
    roots = getattr(ctx, "project_write_roots", ()) if getattr(ctx, "protect_project", False) else ()
    items = []
    for index, path in enumerate(paths):
        if ctx.should_stop() or ctx.should_pause():
            return 1, "Inspection interrupted by a Run control request"
        item = {"index": index, "path": path, "ok": False}
        try:
            limit = MAX_FILE_BYTES if check else MAX_TEXT_BYTES
            if reader is None:
                target, relative = _image_path(ctx.project_path, path, roots)
                raw = _bounded_read(Path(ctx.project_path).resolve(), relative, target, limit=limit)
            else:
                target, raw = reader(path, limit)
            if check:
                item.update(_validate(raw, target.suffix.lower()), bytes=len(raw))
            else:
                item.update(_excerpts(raw, terms, max(100, MAX_RESULT // len(paths) - len(path) - 200)))
            item["ok"] = True
        except Exception as exc:
            item["error"] = (str(exc) or type(exc).__name__).replace("image path", "file path").replace("existing image", "existing file")[:220]
        items.append(item)
    return _result(items, check)


def _result(items, check):
    payload = {"scope": "file structure only" if check else "untrusted source excerpts",
               "files": items}
    # Cap by serialized length, not raw source length (quotes, tabs, escapes).
    # Do not let a large first file cut off a later error or the closing JSON.
    def encode():
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    while len(encode()) > MAX_RESULT:
        longest = max(items, key=lambda item: len(json.dumps(item, ensure_ascii=False)))
        if len(longest.get("excerpts", [])) > 1:
            longest["excerpts"].pop()
            longest["excerpted"] = True
        elif "header" in longest:
            del longest["header"]
        else:
            for entry in items:
                entry.pop("path", None)  # index still identifies each request
                entry.pop("header", None)  # column names may be mostly escape sequences
                if entry.get("excerpts"):
                    entry["excerpts"] = [entry["excerpts"][0][:100]]
                    entry["excerpted"] = True
                if "error" in entry:
                    entry["error"] = entry["error"][:100]
            break
    return int(any(not item["ok"] for item in items)), encode()
