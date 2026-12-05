from __future__ import annotations

import json
import threading

from backend.services.biolab import project_scientific_findings_service as service
from backend.services.biolab.workspace.workspace_state_service import load_workspace_document


def test_concurrent_legacy_summary_writes_remain_atomic_under_workspace_lock(tmp_path):
    project = tmp_path / "project"
    errors: list[Exception] = []

    def writer(value: str) -> None:
        try:
            service._write_legacy_summary_file(str(project), {"value": value})
        except Exception as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(value,)) for value in ("first", "second")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    summary_path = project / ".biolab" / "finding_summary.json"
    projection = json.loads(summary_path.read_text(encoding="utf-8"))
    authority = load_workspace_document(str(project), "finding_summary")
    assert projection == authority
    assert projection["value"] in {"first", "second"}
    assert list((project / ".biolab").rglob("*.tmp")) == []
