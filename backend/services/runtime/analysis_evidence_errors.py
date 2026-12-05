"""Bounded, machine-readable finish feedback; never a scientific verdict."""
from __future__ import annotations

import json


MAX_ISSUES = 20
MAX_ISSUE_BYTES = 8192


def _safe_text(value, maximum):
    return str(value).replace("\x00", "\ufffd").encode("utf-8", "replace").decode("utf-8")[:maximum]


class AnalysisEvidenceError(ValueError):
    """Compatible with existing finish rejection handling and bounded on wire."""

    def __init__(self, issues):
        bounded = []
        for issue in issues:
            row = {
                "code": _safe_text(issue.get("code", "invalid_evidence"), 80),
                "field": _safe_text(issue.get("field", "manifest"), 160),
                "repair_class": _safe_text(issue.get("repair_class", "verification_required"), 80),
                "details": _safe_text(issue.get("details", "Invalid analysis evidence"), 500),
                "blocked_by": [_safe_text(value, 80) for value in issue.get("blocked_by", [])[:8]],
            }
            candidate = bounded + [row]
            envelope = {"schema": "analysis-evidence-errors-v1", "issues": candidate}
            if len(candidate) > MAX_ISSUES or len(json.dumps(envelope, ensure_ascii=False).encode("utf-8")) > MAX_ISSUE_BYTES:
                break
            bounded = candidate
        self.issues = bounded or [{"code": "invalid_evidence", "field": "manifest",
            "repair_class": "verification_required", "details": "Invalid analysis evidence", "blocked_by": []}]
        super().__init__(json.dumps({"schema": "analysis-evidence-errors-v1", "issues": self.issues}, ensure_ascii=False))


class IssueCollector:
    def __init__(self):
        self.issues = []
        self.error_count = 0

    def add(self, code, field, details, *, repair_class="verification_required", blocked_by=()):
        self.error_count += 1
        if len(self.issues) < MAX_ISSUES:
            self.issues.append({"code": code, "field": field, "repair_class": repair_class,
                                "details": str(details), "blocked_by": list(blocked_by)})

    def check(self, code, field, operation, *, repair_class="verification_required"):
        try:
            return True, operation()
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            self.add(code, field, exc, repair_class=repair_class)
            return False, None

    def raise_if_any(self):
        if self.issues:
            raise AnalysisEvidenceError(self.issues)


def check_receipt_budget(receipt):
    """Mirror publication's finite UTF-8/32KiB gate while the Run can repair."""
    try:
        raw = json.dumps(receipt, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(raw) > 32768:
            raise ValueError("The verification receipt exceeds 32 KiB; shorten redundant evidence metadata, not scientific results")
        pending = [receipt]
        while pending:
            item = pending.pop()
            if isinstance(item, str) and "\x00" in item:
                raise ValueError("Verification receipt contains a NUL character")
            if isinstance(item, dict):
                pending.extend(item.keys())
                pending.extend(item.values())
            elif isinstance(item, (list, tuple)):
                pending.extend(item)
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        raise AnalysisEvidenceError([{"code": "receipt_budget", "field": "evidence_metadata",
            "repair_class": "metadata_only", "details": str(exc)}]) from exc
    return receipt
