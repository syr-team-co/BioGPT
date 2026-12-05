"""Server-read, bounded input witnesses. Literal presence is not scientific validation.

Only declared concrete Run inputs are eligible; output files and project control
files never become source evidence. No model calls, writes, or full-tree scans.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import PurePosixPath
import stat

SCHEMA = "source-input-evidence-v1"
MAX_FILES, MAX_ENTRIES, MAX_DEPTH = 12, 128, 4
MAX_FILE_BYTES, MAX_READ_BYTES, MAX_PREVIEW_CHARS = 1024 * 1024, 2 * 1024 * 1024, 32000
TEXT_SUFFIXES = {".md", ".txt", ".csv", ".tsv", ".json", ".py", ".r", ".log", ".yaml", ".yml"}


class InputChangedError(ValueError):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _path(value):
    from backend.services.mapcore.planning_dependencies import relative_path
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("Input citation requires a concrete project-relative path")
    path = relative_path(value, allow_root_name=True)
    if not path or any(c in path for c in "*?[]") or any(p.startswith(".") for p in PurePosixPath(path).parts):
        raise ValueError("Input citation requires an ordinary concrete path")
    return path


def citations(submission):
    if submission is None:
        return []
    if not isinstance(submission, dict) or set(submission) - {"correction", "input_citations"}:
        raise ValueError("source_submission accepts optional correction and input_citations only")
    rows = submission.get("input_citations", [])
    if not isinstance(rows, list) or len(rows) > 8:
        raise ValueError("Provide at most 8 input citations")
    out = []
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"path", "quote"}
                or not isinstance(row["quote"], str) or not row["quote"].strip()
                or len(row["quote"]) > 800 or "\x00" in row["quote"]):
            raise ValueError("Each input citation requires a path and an exact 1-800 character quote")
        item = {"path": _path(row["path"]), "quote": row["quote"]}
        if item not in out:
            out.append(item)
    return out


def _roots(contract):
    roots = []
    for value in [r.get("path") for r in contract.get("input_refs", [])] + [
            r.get("input") for r in contract.get("raw_inputs", [])]:
        try:
            path = _path(value)
        except ValueError:
            continue  # Historical descriptive/glob inputs are not read grants.
        if path not in roots:
            roots.append(path)
    return roots


def _allowed(path, contract, roots):
    output = contract["output_dir"].rstrip("/")
    return (path != output and not path.startswith(output + "/")
            and any(path == r or path.startswith(r + "/") for r in roots))


def _read(fs, path):
    fs.ordinary_path(path)  # Lexical scope, control paths, and every parent link.
    with fs.parent_fd(path) as parent:
        fd = os.open(PurePosixPath(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ValueError("Input evidence must be a regular, non-linked file")
        if not 0 < before.st_size <= MAX_FILE_BYTES:
            raise ValueError("Input evidence file exceeds the bounded text limit or is empty")
        raw = stream.read(MAX_FILE_BYTES + 1)
        after = os.fstat(stream.fileno())
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    if any(getattr(before, k) != getattr(after, k) for k in fields) or len(raw) != before.st_size:
        raise InputChangedError("Input changed while reading source evidence")
    text = raw.decode("utf-8-sig")
    if "\x00" in text:
        raise ValueError("Binary input is not text evidence")
    return text, {"path": path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                  "stat": [getattr(after, k) for k in fields]}


def build_input_evidence(files, contract, source_receipt, *, requested=(), snapshot=None, explicit_only=False):
    fs, roots = files._filesystem(), _roots(contract)
    raw_roots = []
    for item in contract.get("raw_inputs", []):
        try:
            raw_roots.append(_path(item.get("input")))
        except ValueError:
            pass
    chosen, candidates, omitted = [], set(), []
    discovered = 0
    def omit(path, why):
        if len(omitted) < 24:
            omitted.append({"path": path, "reason": why})
    def collect(path, depth=0):
        nonlocal discovered
        if discovered >= MAX_ENTRIES:
            omit(path, "input discovery limit; evidence is incomplete")
            return
        discovered += 1  # Directories count too; empty trees must be bounded.
        try:
            target = fs.ordinary_path(path)
            if target.is_dir():
                if depth >= MAX_DEPTH:
                    omit(path, "input depth limit")
                    return
                with os.scandir(target) as entries:
                    for i, entry in enumerate(entries):
                        if i >= MAX_ENTRIES or discovered >= MAX_ENTRIES:
                            omit(path, "input discovery limit")
                            break
                        if not entry.name.startswith("."):
                            collect(path + "/" + entry.name, depth + 1)
            elif target.is_file():
                candidates.add(path)
        except (OSError, ValueError):
            omit(path, "input unavailable or linked")
    for row in requested:
        path = _path(row["path"])
        if not _allowed(path, contract, roots):
            raise ValueError("Citation is not a declared input: " + path)
        chosen.append(path)
    if not explicit_only:
        for root in roots:
            if snapshot is not None and any(p == root or p.startswith(root + "/") for p in snapshot):
                candidates.update(p for p in snapshot if p == root or p.startswith(root + "/"))
            else:
                collect(root)
        chosen += sorted(candidates, key=lambda p: (PurePosixPath(p).suffix.lower() not in {".md", ".txt", ".json"}, p))
    views, witnesses, checked, read_bytes = {}, [], [], 0
    for path in dict.fromkeys(chosen):
        quoted = [q["quote"] for q in requested if q["path"] == path]
        if not _allowed(path, contract, roots) or PurePosixPath(path).suffix.lower() not in TEXT_SUFFIXES:
            if quoted:
                raise ValueError("Citation is not an eligible text input: " + path)
            continue
        if len(witnesses) >= MAX_FILES or read_bytes >= MAX_READ_BYTES:
            if quoted:
                raise ValueError("Input citation budget exceeded")
            omit(path, "source preview limit; remaining inputs not shown")
            continue
        try:
            target = fs.ordinary_path(path)
            if snapshot is not None and any(path == r or path.startswith(r + "/") for r in raw_roots):
                from backend.services.files.mapcore_content import stat_token
                if path not in snapshot or stat_token(target) != snapshot[path]:
                    raise InputChangedError("Input differs from its Run launch snapshot: " + path)
            if target.stat().st_size > min(MAX_FILE_BYTES, MAX_READ_BYTES - read_bytes):
                raise ValueError("Input exceeds remaining evidence read budget")
            text, row = _read(fs, path)
            if snapshot is not None and any(path == r or path.startswith(r + "/") for r in raw_roots):
                if snapshot.get(path) != row["stat"]:
                    raise InputChangedError("Input differs from its Run launch snapshot")
        except (OSError, ValueError, UnicodeError) as exc:
            if isinstance(exc, InputChangedError):
                raise
            if quoted:
                raise ValueError("Cannot verify input citation " + path + ": " + str(exc)) from exc
            omit(path, str(exc)[:180])
            continue
        read_bytes += row["bytes"]
        # Keep small sources complete within the shared budget. A fixed short
        # prefix can needlessly hide the tail of a tiny table and make a
        # supported result impossible to review (e.g. rows 211-240 of a 5KB CSV).
        remaining = MAX_PREVIEW_CHARS - sum(map(len, views.values()))
        preview = text if len(text) <= remaining else text[:min(4000, remaining)]
        for quote in quoted:
            if quote not in text:
                raise ValueError("Input quote is not present verbatim in " + path)
            line = text[:text.index(quote)].count("\n") + 1
            checked.append({"path": path, "quote": quote, "start_line": line, "sha256": row["sha256"]})
            if quote not in preview:
                preview += "\n[server-verified quoted excerpt]\n" + quote
        if len(preview) > remaining:
            if quoted:
                raise ValueError("Quoted input exceeds review preview budget")
            omit(path, "source preview character limit")
            continue
        views[path] = preview
        witnesses.append({**row, "preview_sha256": hashlib.sha256(preview.encode()).hexdigest(),
                          "complete_preview": preview == text})
    payload = {"schema": SCHEMA, "action_id": contract["action_id"], "execution_run_id": contract["execution_run_id"],
        "contract_sha256": digest(contract), "source_receipt_sha256": source_receipt["receipt_sha256"],
        "files": witnesses, "verified_input_excerpts": views, "verified_citations": checked, "omitted": omitted,
        "scientific_validation": False}
    payload["sha256"] = digest(payload)
    return payload


def validate_input_evidence(contract, receipt, evidence):
    if (not isinstance(evidence, dict) or evidence.get("schema") != SCHEMA
            or evidence.get("action_id") != contract["action_id"] or evidence.get("execution_run_id") != contract["execution_run_id"]
            or evidence.get("contract_sha256") != digest(contract) or evidence.get("source_receipt_sha256") != receipt["receipt_sha256"]
            or evidence.get("scientific_validation") is not False
            or evidence.get("sha256") != digest({k: v for k, v in evidence.items() if k != "sha256"})):
        raise ValueError("Input evidence does not bind this Run, source receipt and contract")
    rows, views = evidence.get("files"), evidence.get("verified_input_excerpts")
    if (not isinstance(rows, list) or len(rows) > MAX_FILES or not isinstance(views, dict)
            or len(rows) != len(views) or sum(len(v) for v in views.values() if isinstance(v, str)) > MAX_PREVIEW_CHARS):
        raise ValueError("Invalid source preview bounds")
    roots = _roots(contract)
    for row in rows:
        path = _path(row["path"])
        preview = views.get(path)
        if (not _allowed(path, contract, roots) or not isinstance(preview, str)
                or hashlib.sha256(preview.encode()).hexdigest() != row.get("preview_sha256")):
            raise ValueError("Invalid input preview identity")
    return evidence


def recheck_input_evidence(files, contract, receipt, evidence):
    validate_input_evidence(contract, receipt, evidence)
    for row in evidence["files"]:
        _, now = _read(files._filesystem(), row["path"])
        if any(now[k] != row[k] for k in ("bytes", "sha256", "stat")):
            raise ValueError("Input source evidence changed after review: " + row["path"])
