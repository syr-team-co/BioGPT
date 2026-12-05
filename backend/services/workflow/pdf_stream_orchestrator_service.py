from __future__ import annotations

from typing import Any, Iterator

from backend.services.workflow.pdf_ai_graph_service import run_pdf_ai_stream
from backend.services.workflow.pdf_marker_service import run_marker_stream


def stream_pdf_analysis_events(
    pdf_path_win: str,
    *,
    marker_cmd: str,
    marker_output_base_wsl: str,
    backend_base_url: str,
    llm_client: Any,
    llm_model: str,
) -> Iterator[dict]:
    md_file_wsl = None
    for obj in run_marker_stream(
        pdf_path_win,
        marker_cmd=marker_cmd,
        marker_output_base_wsl=marker_output_base_wsl,
    ):
        if obj.get("type") == "result_path":
            md_file_wsl = obj.get("data")
        yield obj

    if not md_file_wsl:
        yield {"type": "error", "data": "Marker failed to produce MD."}
        return

    for obj in run_pdf_ai_stream(
        str(md_file_wsl),
        marker_output_base_wsl=marker_output_base_wsl,
        backend_base_url=backend_base_url,
        llm_client=llm_client,
        llm_model=llm_model,
    ):
        yield obj
