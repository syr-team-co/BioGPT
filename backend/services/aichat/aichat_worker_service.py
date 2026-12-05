from __future__ import annotations

from typing import Any

from backend.services.biolab.worker import worker_registry_service
from backend.services.biolab.worker.worker_registry_service import list_worker_local_skills, save_worker_local_skill

AI_CHAT_DEFAULT_WORKER_NAME = "AI Chat Assistant"
AI_CHAT_DEFAULT_WORKER_TYPE = "ai_chat_assistant"
AI_CHAT_DEFAULT_PERSONA = (
    "You are AI Chat Assistant, the default general-purpose worker for the AI Chat surface. "
    "Answer clearly, use the bound workspace as the file context, and avoid assuming access "
    "outside that workspace unless the user explicitly expands the scope."
)
_AI_CHAT_DEFAULT_SKILL_VERSION = "2026-06-28-v2"

_BIOINFO_FIGURE_SKILL_PROMPT = """
Use this skill when the user asks AI Chat to create bioinformatics visualizations, including UMAP/t-SNE, volcano plots, heatmaps, dot plots, violin plots, QC plots, enrichment plots, pathway plots, sample composition plots, or publication-style figures.

Workflow:
- Treat the user's request, selected file, and optional file notes as the plotting input.
- Generate executable Python or R code that saves each figure under `output_dir`.
- Prefer established bioinformatics plotting libraries already available in the worker/runtime. For single-cell work, prefer Seurat/R when practical unless the user asks otherwise.
- Make figure titles, legends, axis labels, color scales, and filenames explicit enough that the result can be inspected later.
- After generation, rely on AI Chat's image artifact registry to create Fig Notes for every visual output.

Fig Notes requirements:
- Record the original user input.
- Record the exact plotting code used.
- Record what the figure expresses: biological comparison, groups/clusters/features shown, axes/encoding, normalization or filtering assumptions, and any notable interpretation from the execution result.
- If multiple figures are generated, make each saved filename and its intended meaning clear in the code comments or summary so the artifact registry can preserve that context.
""".strip()

_BIOINFO_FIGURE_EDIT_SKILL_PROMPT = """
Use this skill when the user asks to modify, revise, annotate, restyle, or correct an existing image result.

Workflow:
- First inspect the image artifact context and Fig Notes: original input, code, figure information, edit history, selected region, and source image path.
- If Fig Notes or generated code are missing, use the image artifact inference path before editing: ask AI Chat to infer context from the source path, nearby scripts/logs, and the worker VLM/image-understanding route. Treat that inferred Fig Notes draft as the working context, and keep uncertainty explicit.
- Decide whether the request is best handled by changing the plotting code and regenerating the figure, or by creating a visual edit/annotation version.
- If the user asks to keep the original, create a new edited version. If the user asks to replace/overwrite, use overwrite mode and make that explicit.
- Carry forward the existing Fig Notes and append the edit request, whether the result is a new child image or an overwrite.
- Preserve the original biological meaning unless the user explicitly asks to change the analysis.

When responding:
- Mention whether the output is a new version or an overwrite.
- Keep the image's Fig Notes attached to the resulting artifact.
- If Fig Notes are still missing after inference, say that and reconstruct the best available context from prompt, code, filename, execution log, and visible image content before editing.
""".strip()

_AI_CHAT_DEFAULT_SKILLS = [
    {
        "skill_id": "bioinformatics-figure-generator",
        "display_name": "Bioinformatics Figure Generator",
        "description": "Generate bioinformatics visualization figures and preserve input, code, and figure meaning in Fig Notes.",
        "prompt_markdown": _BIOINFO_FIGURE_SKILL_PROMPT,
        "triggers": {
            "keywords": [
                "bioinformatics visualization",
                "figure",
                "plot",
                "UMAP",
                "volcano",
                "heatmap",
                "dotplot",
                "violin",
                "可视化",
                "画图",
                "生物信息学图片",
            ]
        },
    },
    {
        "skill_id": "bioinformatics-figure-editor",
        "display_name": "Bioinformatics Figure Editor",
        "description": "Modify image results after reading Fig Notes, with either overwrite or new-version output.",
        "prompt_markdown": _BIOINFO_FIGURE_EDIT_SKILL_PROMPT,
        "triggers": {
            "keywords": [
                "edit image",
                "modify figure",
                "revise plot",
                "annotate image",
                "overwrite image",
                "修改图片",
                "改图",
                "覆盖图片",
                "新生成",
            ]
        },
    },
]


def _ensure_default_ai_chat_skills(worker_id: int) -> None:
    try:
        existing_by_id = {str(row.get("id") or "").strip(): row for row in list_worker_local_skills(worker_id)}
    except Exception:
        existing_by_id = {}
    for skill in _AI_CHAT_DEFAULT_SKILLS:
        skill_id = str(skill["skill_id"])
        existing = existing_by_id.get(skill_id)
        source = existing.get("source") if isinstance(existing, dict) and isinstance(existing.get("source"), dict) else {}
        source_kind = str(source.get("kind") or source.get("source_type") or "").strip()
        existing_version = str(source.get("version") or "").strip()
        if existing and source_kind != "ai_chat_default_skill":
            continue
        if existing and existing_version == _AI_CHAT_DEFAULT_SKILL_VERSION:
            continue
        try:
            save_worker_local_skill(
                worker_id=worker_id,
                skill_id=skill_id,
                display_name=str(skill["display_name"]),
                description=str(skill["description"]),
                prompt_markdown=str(skill["prompt_markdown"]),
                category="ai-chat-default",
                source_payload={
                    "kind": "ai_chat_default_skill",
                    "source_type": "built_in_default",
                    "slug": skill_id,
                    "version": _AI_CHAT_DEFAULT_SKILL_VERSION,
                },
                triggers=skill.get("triggers") if isinstance(skill.get("triggers"), dict) else {},
                maturity="validated",
            )
        except Exception:
            continue


def ensure_default_ai_chat_worker() -> dict[str, Any]:
    """Return the default AI Chat worker, creating it when missing."""
    worker = worker_registry_service.find_worker_by_name(
        AI_CHAT_DEFAULT_WORKER_NAME,
        worker_type=AI_CHAT_DEFAULT_WORKER_TYPE,
        saved_only=False,
    )
    if worker is None:
        worker = worker_registry_service.create_worker_record(
            worker_name=AI_CHAT_DEFAULT_WORKER_NAME,
            worker_type=AI_CHAT_DEFAULT_WORKER_TYPE,
            persona_prompt=AI_CHAT_DEFAULT_PERSONA,
            is_saved=True,
        )
    try:
        _ensure_default_ai_chat_skills(int(worker.id))
    except Exception:
        pass
    return {
        "worker_id": int(worker.id),
        "worker_name": str(worker.worker_name or AI_CHAT_DEFAULT_WORKER_NAME).strip(),
        "worker_type": str(worker.worker_type or AI_CHAT_DEFAULT_WORKER_TYPE).strip(),
        "persona_prompt": str(getattr(worker, "persona_prompt", "") or AI_CHAT_DEFAULT_PERSONA).strip(),
        "docker_image_id": str(getattr(worker, "docker_image_id", "") or "").strip(),
    }
