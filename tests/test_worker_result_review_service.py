from __future__ import annotations

import json
import zipfile
from types import SimpleNamespace


class _FakeCompletions:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=json.dumps(self.payload))
                )
            ]
        )


class _SequencedCompletions:
    def __init__(self, contents):
        self.contents = list(contents)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        content = self.contents.pop(0) if self.contents else ""
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


def _fake_client(payload):
    completions = _FakeCompletions(payload)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions)), completions


def _sequenced_client(*contents):
    completions = _SequencedCompletions(contents)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions)), completions


def test_result_review_parser_extracts_json_from_codex_style_text():
    from backend.services.biolab.worker.worker_result_review_service import (
        _parse_review_response,
    )

    payload = _parse_review_response(
        'Result review:\n```json\n{"direct_answer":"done"}\n```\n'
    )

    assert payload == {"direct_answer": "done"}


def test_artifact_snapshots_read_actual_table_and_report(tmp_path):
    from backend.services.biolab.worker.worker_result_review_service import (
        build_artifact_snapshots,
    )

    output = tmp_path / "outputs" / "act_1"
    output.mkdir(parents=True)
    (output / "manifest.tsv").write_text(
        "sample_id\tready\nL\tTRUE\nTC\tTRUE\n",
        encoding="utf-8",
    )
    (output / "summary.md").write_text(
        "# Summary\n\nFound 2 samples and both are ready.",
        encoding="utf-8",
    )

    snapshots = build_artifact_snapshots(
        str(tmp_path),
        ["outputs/act_1/manifest.tsv", "outputs/act_1/summary.md", "../outside.txt"],
    )

    assert [item["path"] for item in snapshots] == [
        "outputs/act_1/manifest.tsv",
        "outputs/act_1/summary.md",
    ]
    assert snapshots[0]["row_count"] == 2
    assert snapshots[0]["columns"] == ["sample_id", "ready"]
    assert snapshots[0]["preview_rows"][0]["sample_id"] == "L"
    assert "Found 2 samples" in snapshots[1]["preview"]


def test_result_review_uses_actual_artifacts_and_passes_completion_gate(tmp_path):
    from backend.services.biolab.worker.worker_result_review_service import (
        result_digest_completes_action,
        review_execution_result,
    )

    output = tmp_path / "outputs" / "act_1"
    output.mkdir(parents=True)
    (output / "manifest.tsv").write_text(
        "sample_id\tready\nL\tTRUE\nTC\tTRUE\n",
        encoding="utf-8",
    )
    client, completions = _fake_client(
        {
            "direct_answer": "Two samples were found and both contain the required inputs.",
            "key_observations": ["The manifest contains two samples."],
            "evidence": [
                {
                    "claim": "The manifest contains two samples.",
                    "source": "outputs/act_1/manifest.tsv",
                    "selector": "rows=1-2",
                }
            ],
            "limitations": [],
            "goal_status": "met",
            "next_step": "Create the analysis objects.",
        }
    )

    digest = review_execution_result(
        client=client,
        model="test-model",
        project_path=str(tmp_path),
        action_id="act_1",
        instruction="Inventory every input sample and report whether it is ready.",
        completion_criteria=["Every detected sample is listed and readiness is reported."],
        stdout="Found 2 samples.",
        stderr="",
        proposed_summary="I will write a manifest.",
        output_files=["outputs/act_1/manifest.tsv"],
    )

    assert completions.calls
    prompt = completions.calls[0]["messages"][0]["content"]
    assert "Found 2 samples" in prompt
    assert "preview_rows" in prompt
    assert digest["goal_status"] == "met"
    assert result_digest_completes_action(digest) is True


def test_result_review_without_evidence_cannot_complete(tmp_path):
    from backend.services.biolab.worker.worker_result_review_service import (
        result_digest_completes_action,
        review_execution_result,
    )

    client, _completions = _fake_client(
        {
            "direct_answer": "The report is complete.",
            "key_observations": ["A report was produced."],
            "evidence": [],
            "limitations": [],
            "goal_status": "met",
            "next_step": "Continue.",
        }
    )
    digest = review_execution_result(
        client=client,
        model="test-model",
        project_path=str(tmp_path),
        action_id="act_2",
        instruction="Answer the task from the report.",
        completion_criteria=["The answer cites report evidence."],
        stdout="",
        stderr="",
        proposed_summary="A report should be created.",
        output_files=[],
    )

    assert digest["goal_status"] == "needs_review"
    assert result_digest_completes_action(digest) is False
    assert any("evidence-linked" in item for item in digest["limitations"])


def test_docx_result_requires_rendered_page_preview_before_completion(tmp_path):
    from backend.services.biolab.worker.worker_result_review_service import (
        review_execution_result,
    )

    docx_path = tmp_path / "manuscript.docx"
    with zipfile.ZipFile(docx_path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Illustrated manuscript</w:t></w:r></w:p></w:body></w:document>",
        )
        archive.writestr("word/media/figure_1.png", b"not-a-real-image")
    client, _completions = _fake_client(
        {
            "direct_answer": "The DOCX was generated.",
            "key_observations": ["The package contains one embedded figure."],
            "evidence": [
                {
                    "claim": "The package contains one embedded figure.",
                    "source": "manuscript.docx",
                    "selector": "OOXML package media",
                }
            ],
            "limitations": [],
            "goal_status": "met",
            "next_step": "Deliver it.",
        }
    )

    digest = review_execution_result(
        client=client,
        model="test-model",
        project_path=str(tmp_path),
        action_id="act_docx",
        instruction="Generate an illustrated Word document.",
        completion_criteria=["Render and visually inspect the DOCX."],
        stdout="",
        stderr="",
        proposed_summary="",
        output_files=["manuscript.docx"],
    )

    assert digest["artifact_snapshots"][0]["docx_readable"] is True
    assert digest["artifact_snapshots"][0]["embedded_images"] == 1
    assert digest["goal_status"] == "needs_review"
    assert any("rendered page preview" in item for item in digest["limitations"])


def test_result_review_retries_empty_codex_response_with_explicit_json_contract(tmp_path):
    from backend.services.biolab.worker.worker_result_review_service import (
        review_execution_result,
    )

    output = tmp_path / "summary.md"
    output.write_text("# Summary\n\nFound five readable samples.", encoding="utf-8")
    reviewed = {
        "direct_answer": "Five readable samples were found.",
        "key_observations": ["The report states that five samples were found."],
        "evidence": [
            {
                "claim": "Five readable samples were found.",
                "source": "summary.md",
                "selector": "Summary",
            }
        ],
        "limitations": [],
        "goal_status": "met",
        "next_step": "Continue.",
    }
    client, completions = _sequenced_client("", json.dumps(reviewed))

    digest = review_execution_result(
        client=client,
        model="test-model",
        project_path=str(tmp_path),
        action_id="act_retry",
        instruction="Read the report.",
        completion_criteria=["Report the sample count."],
        stdout="",
        stderr="",
        proposed_summary="",
        output_files=["summary.md"],
    )

    assert len(completions.calls) == 2
    assert "exactly one valid JSON object" in completions.calls[1]["messages"][-1]["content"]
    assert digest["goal_status"] == "met"


def test_result_review_uses_evidence_linked_fallback_when_retry_stays_invalid(tmp_path):
    from backend.services.biolab.worker.worker_result_review_service import (
        result_digest_completes_action,
        review_execution_result,
    )

    output = tmp_path / "summary.md"
    output.write_text("# Summary\n\nFound five readable samples.", encoding="utf-8")
    client, completions = _sequenced_client("not json", "still not json")

    digest = review_execution_result(
        client=client,
        model="test-model",
        project_path=str(tmp_path),
        action_id="act_fallback",
        instruction="Read the report.",
        completion_criteria=["Report the sample count."],
        stdout="",
        stderr="",
        proposed_summary="",
        output_files=["summary.md"],
    )

    assert len(completions.calls) == 2
    assert digest["goal_status"] == "needs_review"
    assert digest["evidence"][0]["source"] == "summary.md"
    assert "Found five readable samples" in digest["key_observations"][0]
    assert digest["review_error"]["code"] == "invalid_structured_response"
    assert result_digest_completes_action(digest) is False
