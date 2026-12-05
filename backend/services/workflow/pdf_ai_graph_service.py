from __future__ import annotations

import json
import os
import re
import traceback
from typing import Any, Iterator

BRANCHED_WORKFLOW_PROMPT = """
                You are an expert bioinformatics workflow architect.
                Your task is to analyze the scientific paper and reconstruct the detailed **Experimental and Analytical Workflow**.

                **CRITICAL GOAL**: Detect **BRANCHING** logic. Do not just list steps linearly.

                **Layout Instructions (ReactFlow Coordinates):**
                1. **Y-axis (Time/Sequence)**: Start at y=0. Increase y by 100-150 for each subsequent step.
                2. **X-axis (Parallel Tracks)**:
                   - **Main/Central Flow**: x = 250
                   - **Left Branch** (e.g., DNA sequencing, Control Group): x = 0 to 100
                   - **Right Branch** (e.g., RNA sequencing, Treatment Group): x = 400 to 500
                   - **Far Right Branch** (e.g., Validation): x = 600+

                **Requirements:**
                1. **Nodes**: Extract 10-25 specific steps.
                   - Label them clearly (e.g., "Sample Collection", "WGS (DNA)", "scRNA-seq (RNA)", "GATK Variant Calling", "Seurat Clustering").
                2. **Edges**: Connect them logically.
                   - If a sample splits into two experiments, connect the parent node to BOTH child nodes.
                3. **Output Format**: Pure JSON only.

                **Example Structure:**
                {
                  "nodes": [
                    { "id": "1", "data": { "label": "Start: 50 Patients" }, "position": { "x": 250, "y": 0 }, "type": "default" },
                    { "id": "2a", "data": { "label": "DNA Extraction" }, "position": { "x": 100, "y": 150 }, "type": "default" },
                    { "id": "2b", "data": { "label": "RNA Extraction" }, "position": { "x": 400, "y": 150 }, "type": "default" },
                    { "id": "3", "data": { "label": "Integration Analysis" }, "position": { "x": 250, "y": 300 }, "type": "default" }
                  ],
                  "edges": [
                    { "id": "e1-2a", "source": "1", "target": "2a" },
                    { "id": "e1-2b", "source": "1", "target": "2b" },
                    { "id": "e2-3", "source": "2a", "target": "3" },
                    { "id": "e3-3", "source": "2b", "target": "3" }
                  ]
                }
                """


def _collect_image_urls(
    md_file_wsl: str,
    *,
    marker_output_base_wsl: str,
    backend_base_url: str,
) -> tuple[list[str], list[dict]]:
    image_urls: list[str] = []
    events: list[dict] = []
    article_dir = os.path.dirname(md_file_wsl)
    events.append({"type": "log", "data": f"Scanning images in: {article_dir}"})

    try:
        if os.path.exists(article_dir):
            for file_name in os.listdir(article_dir):
                if not file_name.lower().endswith((".png", ".jpg", ".jpeg")):
                    continue
                rel_path = os.path.relpath(os.path.join(article_dir, file_name), marker_output_base_wsl)
                rel_path = rel_path.replace("\\", "/")
                full_url = f"{backend_base_url}/api/workflow/marker_images/{rel_path}"
                image_urls.append(full_url)
        events.append({"type": "log", "data": f"Found {len(image_urls)} images."})
    except Exception as e:
        events.append({"type": "log", "data": f"Image scan warning: {str(e)}"})

    return image_urls, events


def _resolve_markdown_path(md_file_wsl: str, marker_output_base_wsl: str) -> str | None:
    if os.path.exists(md_file_wsl):
        return md_file_wsl
    alt_path = os.path.join(marker_output_base_wsl, os.path.basename(md_file_wsl))
    if os.path.exists(alt_path):
        return alt_path
    return None


def _clean_llm_json(raw_text: str) -> str:
    clean_content = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    json_match = re.search(r"```json\s*(.*?)\s*```", clean_content, flags=re.DOTALL)
    if json_match:
        return json_match.group(1)

    start = clean_content.find("{")
    end = clean_content.rfind("}")
    if start != -1 and end != -1:
        return clean_content[start : end + 1]
    return clean_content


def run_pdf_ai_stream(
    md_file_wsl: str,
    *,
    marker_output_base_wsl: str,
    backend_base_url: str,
    llm_client: Any,
    llm_model: str,
) -> Iterator[dict]:
    image_urls, image_scan_events = _collect_image_urls(
        md_file_wsl,
        marker_output_base_wsl=marker_output_base_wsl,
        backend_base_url=backend_base_url,
    )
    for event in image_scan_events:
        yield event

    yield {"type": "log", "data": f"Reading MD and asking {llm_model} for branched analysis..."}

    try:
        resolved_md_path = _resolve_markdown_path(md_file_wsl, marker_output_base_wsl)
        if not resolved_md_path:
            yield {"type": "error", "data": "MD file not found."}
            return

        with open(resolved_md_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        if len(content) > 100000:
            content = content[:100000] + "\n...(truncated)"

        response = llm_client.chat.completions.create(
            model=llm_model,
            messages=[
                {"role": "system", "content": BRANCHED_WORKFLOW_PROMPT},
                {"role": "user", "content": f"Paper Content (Markdown):\n\n{content}"},
            ],
            temperature=0.7,
        )

        result_content = response.choices[0].message.content
        clean_content = _clean_llm_json(result_content)
        try:
            graph_data = json.loads(clean_content)
            yield {
                "type": "done",
                "data": graph_data,
                "md_path": resolved_md_path,
                "images": image_urls,
            }
        except json.JSONDecodeError:
            yield {"type": "error", "data": "Failed to parse AI JSON output."}
            safe_preview = clean_content[:200]
            yield {"type": "log", "data": f"RAW OUTPUT: {safe_preview}..."}
    except Exception as e:
        err_detail = traceback.format_exc()
        yield {"type": "error", "data": f"AI Failed: {str(e)}"}
        for line in err_detail.split("\n"):
            if line.strip():
                yield {"type": "log", "data": f"[TRACE] {line}"}
