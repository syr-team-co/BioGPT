"""Distinguish plan promises from evidence of delivered files.

Availability alone is not provenance: older file observation could invalidate
a superseded promise even though that record never represented a real file.
"""


def is_plan_output_placeholder(artifact):
    """Recognize only unfulfilled promises, including old misclassifications.

    Any Run identity or content evidence (even zero bytes/an empty stamp) keeps
    a record in the real-artifact validation path. Trashed, archived and staged
    records are never bypassed using this predicate.
    """
    return (
        artifact.get("producer_plan_version") is not None
        and artifact.get("availability") in {"planned", "superseded", "withdrawn", "unavailable"}
        and not artifact.get("producer_execution_run_id")
        and not any(artifact.get(key) is not None for key in ("sha256", "bytes", "verified_stamp"))
        and not artifact.get("archived")
        and not artifact.get("staged")
    )
