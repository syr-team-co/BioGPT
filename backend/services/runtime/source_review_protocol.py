"""Bounded citation-only recovery. Never recomputes, edits files or relaxes proof."""
from copy import deepcopy
import hashlib
import json
from pathlib import PurePosixPath


def evidence_ids(views):
    return {f"E{i}": path for i, path in enumerate(sorted(views), 1)}


def _text(value):
    # The audit may contain a rejected response, including NUL. PostgreSQL
    # JSONB cannot store that character; preserve its hash, not unsafe bytes.
    return value.replace("\x00", "\ufffd").encode("utf-8", "replace").decode("utf-8")


def _path(value, views, output_dir):
    if not isinstance(value, str) or len(value) > 4096 or "\x00" in value:
        return None
    if value in views:
        return value
    value = value.strip().strip("`").replace("\\", "/")
    if ".." in PurePosixPath(value).parts:
        return None
    if value.startswith("/workspace/project_data/"):
        value = value[len("/workspace/project_data/"):]
    value = value.removeprefix("./")
    if value in views:
        return value
    candidate = output_dir.rstrip("/") + "/" + value
    return candidate if not value.startswith("/") and candidate in views else None


def _quote(value, preview):
    if not isinstance(value, str) or not value.strip() or len(value) > 1200 or "\x00" in value:
        return None
    # No fuzzy matching, punctuation changes, paraphrases, or cross-file search.
    # Strip presentation wrappers only if the resulting quote is literally in
    # this exact server-verified preview. Persist its original source bytes.
    choices = [value, value.strip()]
    if value.strip().startswith("`") and value.strip().endswith("`"):
        choices.append(value.strip()[1:-1])
    for choice in choices:
        if choice and choice in preview:
            return choice
        normalized = preview.replace("\r\n", "\n")
        wanted = choice.replace("\r\n", "\n")
        if not wanted or wanted not in normalized:
            continue
        start = normalized.index(wanted)
        # Map normalized offsets back to original CRLF positions, then prove
        # exact inclusion again before granting a citation.
        positions = [i for i, ch in enumerate(preview)
                     if not (ch == "\r" and preview[i:i+2] == "\r\n")]
        end = start + len(wanted)
        exact = preview[positions[start]:positions[end-1]+1]
        if exact.replace("\r\n", "\n") == wanted and exact in preview:
            return exact
    return None


def citation(result, views, ids, output_dir):
    identity = result.get("evidence_id")
    path = _path(result.get("evidence_path"), views, output_dir)
    if identity is not None:
        if not isinstance(identity, str) or identity not in ids:
            return None, "unknown_evidence_id"
        if result.get("evidence_path") is not None and path != ids[identity]:
            return None, "evidence_id_path_conflict"
        path = ids[identity]
    if path is None:
        return None, "unknown_preview_path"
    exact = _quote(result.get("evidence_quote"), views[path])
    if exact is None:
        return None, "quote_not_in_selected_preview"
    return {"evidence_path": path, "evidence_quote": exact,
            "evidence_id": next(key for key, value in ids.items() if value == path)}, None


def review_with_citation_recovery(prompt, views, ids, output_dir, request, parse, *, record=None):
    audit = {"schema": "source-review-audit-v1", "evidence_ids": ids,
             "verified_previews": views, "attempts": []}

    def save():
        if record is not None:
            record(deepcopy(audit))  # Persist before parsing, not only on success.

    def ask(text):
        row = {"attempt": len(audit["attempts"]) + 1, "status": "requested",
               "prompt_sha256": hashlib.sha256(text.encode()).hexdigest()}
        audit["attempts"].append(row)
        save()
        try:
            raw = request(text)
        except Exception as exc:
            row.update(status="transport_error", error_type=type(exc).__name__)
            save()
            raise
        row.update(status="received", reply_type=type(raw).__name__)
        if isinstance(raw, str):
            row.update(raw_reply=_text(raw[:12000]), raw_reply_truncated=len(raw) > 12000,
                       raw_reply_sanitized=_text(raw[:12000]) != raw[:12000],
                       raw_reply_sha256=hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest())
        save()
        try:
            value = parse(raw)
        except ValueError:
            row.update(status="protocol_error", reason="invalid_verdict_json")
            save()
            return None
        return value

    def outcome(status, detail, **extra):
        return {"status": status, "detail": detail, **extra}

    result = ask(prompt)
    allowed = {"verdict", "detail", "evidence_path", "evidence_quote", "evidence_id"}
    if (result is None or set(result) - allowed or result.get("verdict") not in ("pass", "fail")
            or not isinstance(result.get("detail"), str) or not result["detail"].strip()
            or len(result["detail"]) > 1800 or "\x00" in result["detail"]):
        audit["attempts"][-1].update(status="protocol_error", reason="invalid_verdict")
        save()
        return outcome("error", "Review protocol invalid; analysis files retained, not judged incorrect.")
    try:
        result["detail"].encode("utf-8")
    except UnicodeEncodeError:
        audit["attempts"][-1].update(status="protocol_error", reason="invalid_verdict_encoding")
        save()
        return outcome("error", "Review verdict contains invalid Unicode; analysis files retained.")
    if result["verdict"] == "fail":
        audit["attempts"][-1]["status"] = "rejected"
        save()
        return outcome("failed", result["detail"])
    cited, reason = citation(result, views, ids, output_dir)
    if cited is None:
        audit["attempts"][-1].update(status="citation_mismatch", reason=reason)
        save()
        repair = (
            "Citation-only repair of a read-only review, not a new analysis or adjudication. "
            "The previous verdict=pass and its detail are immutable. Select ONE supplied evidence ID "
            "and copy a short contiguous quote exactly from its preview. Never paraphrase, join passages, "
            "change a result, invoke tools, or edit files. Return JSON only: "
            '{"evidence_id":"E1","evidence_quote":"exact text"}.\n' +
            json.dumps({"previous_verdict": result, "citation_error": reason,
                        "evidence_ids": ids, "verified_previews": views}, ensure_ascii=True))
        repaired = ask(repair)
        if repaired is None:
            reason = "invalid_citation_repair_json"
        elif set(repaired) - allowed:
            reason = "invalid_citation_repair_fields"
        elif (repaired.get("verdict", "pass") != "pass"
              or repaired.get("detail", result["detail"]) != result["detail"]):
            reason = "adjudication_changed_during_citation_repair"
        else:
            cited, reason = citation(repaired, views, ids, output_dir)
        if cited is None:
            audit["attempts"][-1].update(status="protocol_error", reason=reason or "invalid_citation_repair")
            save()
            return outcome("error", "Review citation unresolved after one citation-only repair: "
                           + (reason or "invalid_citation_repair") + ". Existing analysis files retained; no recomputation.")
    audit["attempts"][-1]["status"] = "passed"
    save()
    return outcome("passed", result["detail"], citation=cited)
