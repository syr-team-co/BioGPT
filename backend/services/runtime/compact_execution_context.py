"""Lossless, deterministic context layout for newly opted-in analysis v2 Runs.

This module neither chooses a profile nor grants execution authority. Callers
must check the server-bound frozen contract. In particular it never shares a
native session between Runs, changes tool schemas, or drops historical turns.
"""
from copy import deepcopy


ORIGINAL_REQUEST_REFERENCE = (
    "[Exact duplicate omitted here: use the complete ORIGINAL REQUEST below.]"
)


def compact_plan_view(plan, *, source_request):
    """Reference only a byte-for-byte repeated original request, never infer it.

    Independent requirements, even near-duplicates, retain their original text.
    This is a model projection; the persisted Plan and approval hash are intact.
    """
    result = deepcopy(plan)
    if not isinstance(source_request, str) or len(source_request) <= len(ORIGINAL_REQUEST_REFERENCE):
        return result
    if result.get("instruction") == source_request:
        result["instruction"] = ORIGINAL_REQUEST_REFERENCE
    steps = result.get("specialist_plan")
    if isinstance(steps, list):
        result["specialist_plan"] = [
            ORIGINAL_REQUEST_REFERENCE if isinstance(step, str) and step == source_request else step
            for step in steps
        ]
    return result


def specialist_sections(*, worker_name, worker_type, model, provider, workdir,
                        context_layers, summary="", project_snapshot="",
                        instance_id="", persona="", source_first=False):
    """Keep unchanged Specialist material before per-Run routing and state.

    The caller supplies the same already-bounded governed file/Skill snapshot
    used by the existing runtime. No new truncation or summarization is applied.
    Dynamic material remains system context, not an editable user instruction.
    """
    stable = [
        f"You are {worker_name}, the project's {worker_type} Specialist executing one isolated confirmed Run.",
        "Follow the original request and explicit user constraints; planner hypotheses are not verified facts.",
        "Use available Skills when relevant and read their required instructions before using them.",
        "Keep supplied environment facts and explicit interpreter choices; do not rescan a known environment without reason.",
        "Do not edit reusable Specialist configuration during a project analysis. Reply briefly in the user's language; preserve names, paths and quoted requirements exactly.",
    ]
    if context_layers:
        stable.extend(("[Context Layers]", context_layers))
    if persona:
        stable.extend(("[Instance persona]", persona))
    dynamic = [
        "[Current Run routing and state; server supplied]",
        f"Current LLM route: model={model}; provider={provider}.",
        f"Current container working directory: {workdir}.",
    ]
    if instance_id:
        dynamic.append(
            "Configuration source: current project Specialist instance " + instance_id
            + ". Library Profile changes do not apply until explicitly synchronized. "
            + ("The original request governs the answer; the confirmed Run bounds govern file access and delivery."
               if source_first else "The confirmed Task Plan remains authoritative.")
        )
    if project_snapshot:
        dynamic.extend(("[Project Context]", project_snapshot))
    if summary:
        dynamic.extend(("[Session Summary]", summary))
    return "\n".join(stable), "\n".join(dynamic)


def append_system_suffix(messages, content):
    """Insert authority-bearing Run data after the stable system prefix.

    Do not parse or move arbitrary profile/user text. Historical messages,
    attachments and provider metadata remain byte-for-byte unchanged.
    """
    result = list(messages)
    index = 0
    while index < len(result) and result[index].get("role") in {"system", "developer"}:
        index += 1
    result.insert(index, {"role": "system", "content": content})
    return result
