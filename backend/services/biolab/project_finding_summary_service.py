from __future__ import annotations

import csv
import json
import os
import re
import time
from typing import Any

from backend.services.biolab.artifact_path_service import existing_project_file_refs
from backend.services.biolab.project_scientific_findings_service import (
    ensure_project_scientific_findings,
)
from backend.services.biolab.task_identity_service import ensure_plan_task_identities
from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)
from backend.services.biolab.workspace.workspace_paths import task_result_path
from backend.services.biolab.workspace.workspace_state_service import (
    load_workspace_document,
    save_workspace_document,
)
from backend.services.shared.logging_service import get_logger, to_log_message

logger = get_logger(__name__)

SUMMARY_REL_PATH = os.path.join(".biolab", "finding_summary.json")
_DISCOVERY_STAGE_ORDER = ["meaning", "validation", "limitations", "next_question"]
_DISCOVERY_STAGE_LABELS = {
    "meaning": "Key finding identified",
    "validation": "Validation plan",
    "limitations": "Limitations review",
    "next_question": "Next scientific question",
}
_DISCOVERY_STAGE_PROGRESS = {
    "pending": 0,
    "meaning": 65,
    "validation": 75,
    "limitations": 88,
    "next_question": 100,
}

_DONE_STATUSES = {"success", "done", "completed", "succeeded"}
_BIO_SIGNAL_RE = re.compile(
    r"(发现|提示|表明|说明|关键|显著|富集|降低|升高|差异|梯度|变化|"
    r"finding|suggest|indicat|enrich|deplet|increase|decrease|differ|gradient|significant|key)",
    re.IGNORECASE,
)
_GENERIC_RE = re.compile(
    r"^(?:(?:completed|task completed|key outputs?(?: generated)?|outputs?(?: files?)?(?: generated)?:|"
    r"saved|generated|exported)\b|(?:成功|完成|已完成|任务已完成|生成|保存|输出))",
    re.IGNORECASE,
)
_NON_FINDING_RE = re.compile(
    r"(未发现可直接使用的稳定细胞类型注释结果表|"
    r"未找到.*(?:注释|annotation).*结果|"
    r"本任务停止为\s*blocked|"
    r"\bblocked\b|"
    r"未进行.*(?:统计检验|差异表达|分析)|"
    r"^若.*(?:启动|整合|对照)|"
    r"扫描了.*(?:目录|文件)|"
    r"发现.*(?:原始矩阵样本目录|文件目录)|"
    r"无法.*(?:分析|比较|注释)|"
    r"缺少.*(?:输入|对象|元数据|metadata))",
    re.IGNORECASE,
)
_CAVEAT_RE = re.compile(
    r"(局限|限制|不足|缺少|样本量|样本数|生物学重复|伪重复|混杂|偏倚|污染|"
    r"caveat|limitation|insufficient|sample size|replicate|pseudoreplication|confound|bias)",
    re.IGNORECASE,
)
_SUPPORT_RE = re.compile(r"(支持|稳健|一致|复现|validated|supported|robust|consistent|replicat)", re.IGNORECASE)
_CHALLENGE_RE = re.compile(
    r"(不支持|削弱|挑战|不稳健|未复现|相反|contradict|not support|not robust|failed to replicate)",
    re.IGNORECASE,
)
_INCONCLUSIVE_RE = re.compile(r"(仍不确定|证据不足|无法判断|inconclusive|uncertain|insufficient)", re.IGNORECASE)
_PARTIAL_EXECUTION_RE = re.compile(
    r"(kernel turn limit|step limit|turn limit|轮次上限|步数上限|"
    r"review the outputs to confirm the final scientific interpretation|"
    r"尚未完成最终|阶段性产出)",
    re.IGNORECASE,
)
_DIAGNOSTIC_OUTPUT_RE = re.compile(
    r"(diagnostic|inventory|inspection|schema|readability|recovery|listing|"
    r"session\.ipynb|block_condition|input_candidate|input_map)",
    re.IGNORECASE,
)
_RESULT_OUTPUT_RE = re.compile(
    r"(report|summary|annotation|marker|dotplot|heatmap|composition|proportion|"
    r"dominance|evidence|cluster|umap|pca|seurat|checkpoint|matrix|table)",
    re.IGNORECASE,
)
_PRIMARY_OUTPUT_RE = re.compile(
    r"(final|report|annotation_table|celltype|dotplot|heatmap|concise|dominance|"
    r"composition|proportion|clustered_umap|cluster_by_sample|review_summary)",
    re.IGNORECASE,
)
_TASK_RESULT_CLASSIFICATION_REVISION = 8
_TASK_QUESTION_RE = re.compile(
    r"^(?:任务问题|科学问题|scientific question|question)\s*[:：]",
    re.IGNORECASE,
)
_CONTROL_LINE_RE = re.compile(
    r"^(?:approach|strategy|task|result|outputs?|现在(?:完成|结束)任务|"
    r"请执行者|交由\s*Sci-?Navi|从现有检查点继续)",
    re.IGNORECASE,
)
_SUMMARY_OUTPUT_RE = re.compile(
    r"(report|summary|conclusion|verdict|review|结果摘要|任务摘要|结论)",
    re.IGNORECASE,
)
_EVIDENCE_TABLE_RE = re.compile(
    r"(candidate.*evidence|evidence.*candidate|top.*(?:signal|finding)|"
    r"global.*test|pairwise.*test|composition.*(?:signal|evidence))",
    re.IGNORECASE,
)
_CONFOUNDING_OUTPUT_RE = re.compile(
    r"(confound|sensitivity|low_confidence|batch.*balance|混杂|敏感性)",
    re.IGNORECASE,
)


def _log_warning(*parts: Any) -> None:
    logger.warning(to_log_message(*parts))


def finding_summary_path(project_path: str) -> str:
    return os.path.join(str(project_path or ""), SUMMARY_REL_PATH)


def _read_existing_summary(project_path: str) -> dict[str, Any]:
    path = finding_summary_path(project_path)
    try:
        data = load_workspace_document(
            project_path,
            "finding_summary",
            legacy_path=path,
        )
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        _log_warning("[FindingSummary] failed to read existing summary:", exc)
        return {}


def _write_summary_file(project_path: str, summary: dict[str, Any]) -> None:
    path = finding_summary_path(project_path)
    save_workspace_document(
        project_path,
        "finding_summary",
        summary,
        compatibility_paths=[path],
    )


def _node_label(node: dict[str, Any] | None, task_id: str) -> str:
    if not isinstance(node, dict):
        return task_id or "task"
    return str(node.get("label") or node.get("step_name") or node.get("id") or task_id or "task").strip()


def _infer_current_objective(plan_data: dict[str, Any], existing: dict[str, Any]) -> str:
    existing_goal = str(existing.get("current_objective") or "").strip()
    if existing_goal:
        return existing_goal
    text_parts: list[str] = [
        str(plan_data.get("plan_name") or ""),
        str(plan_data.get("current_focus") or ""),
    ]
    for node in plan_data.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        text_parts.extend(
            [
                str(node.get("label") or ""),
                str(node.get("description") or ""),
                str(node.get("instruction") or ""),
                str(node.get("reasoning") or ""),
            ]
        )
    text = " ".join(text_parts).lower()
    if re.search(r"(td5|td10|td50|distance|距离|肿瘤|tumou?r|proximity)", text):
        return "Which cell types or states change meaningfully with distance from the tumor?"
    if re.search(r"(scrna|single.cell|seurat|cell type|细胞类型|单细胞)", text):
        return "Which cell populations or states are most notable in this single-cell dataset?"
    return "What biological phenomena do these analysis results reveal?"


def _candidate_lines(*texts: Any) -> list[str]:
    lines: list[str] = []
    for text in texts:
        raw = str(text or "").strip()
        if not raw:
            continue
        for line in re.split(r"[\n。；;]+", raw):
            clean = re.sub(r"^[-*•\d.\s]+", "", line).strip()
            clean = re.sub(r"\s+", " ", clean)
            if 12 <= len(clean) <= 260:
                lines.append(clean)
    return lines


def _extract_key_meaning(*texts: Any) -> str:
    for line in _candidate_lines(*texts):
        if _TASK_QUESTION_RE.search(line) or _CONTROL_LINE_RE.search(line):
            continue
        if _GENERIC_RE.search(line):
            continue
        if _NON_FINDING_RE.search(line):
            continue
        if _BIO_SIGNAL_RE.search(line):
            return line
    return ""


def _extract_explicit_task_answer(*texts: Any) -> str:
    """Read an explicitly labelled Worker answer."""
    preferred_prefix = re.compile(
        r"^(?:一句话任务回答|一句话任务答案|一句话回答|任务回答|任务答案|"
        r"直接回答|一句话结论|结论|task answer|answer)\s*[:：]\s*",
        re.IGNORECASE,
    )
    candidates = _candidate_lines(*texts)
    for line in candidates:
        match = preferred_prefix.match(line)
        if match:
            answer = line[match.end() :].strip()
            if answer and not _TASK_QUESTION_RE.search(answer):
                return answer
    return ""


def _extract_task_answer(*texts: Any) -> str:
    """Read the Worker's own task answer without promoting it to a finding."""
    explicit = _extract_explicit_task_answer(*texts)
    if explicit:
        return explicit
    candidates = _candidate_lines(*texts)
    for line in candidates:
        if _TASK_QUESTION_RE.search(line) or _CONTROL_LINE_RE.search(line):
            continue
        if _GENERIC_RE.search(line) or _NON_FINDING_RE.search(line):
            continue
        return line
    return ""


def _extract_result_evidence(*texts: Any, limit: int = 5) -> list[str]:
    rows: list[str] = []
    for line in _candidate_lines(*texts):
        if _TASK_QUESTION_RE.search(line) or _CONTROL_LINE_RE.search(line):
            continue
        if _GENERIC_RE.search(line) or _NON_FINDING_RE.search(line):
            continue
        if _BIO_SIGNAL_RE.search(line) or re.search(r"\b\d+(?:\.\d+)?%?\b", line):
            if line not in rows:
                rows.append(line)
        if len(rows) >= limit:
            break
    return rows


def _extract_result_limitations(*texts: Any, limit: int = 5) -> list[str]:
    rows: list[str] = []
    for line in _candidate_lines(*texts):
        if _TASK_QUESTION_RE.search(line) or _CONTROL_LINE_RE.search(line):
            continue
        if re.fullmatch(r"(?:outputs?/)?[^\s]+\.(?:csv|tsv|txt|md|json|png|pdf)", line, re.IGNORECASE):
            continue
        if _CAVEAT_RE.search(line) and line not in rows:
            rows.append(line)
        if len(rows) >= limit:
            break
    return rows


def _representative_output_files(output_files: list[str], limit: int = 8) -> list[str]:
    normalized = list(dict.fromkeys(str(item or "").strip() for item in output_files if str(item or "").strip()))

    def _priority(path: str) -> tuple[int, int, int, str]:
        name = os.path.basename(path)
        primary_rank = 0 if _PRIMARY_OUTPUT_RE.search(name) else 1
        result_rank = 0 if _RESULT_OUTPUT_RE.search(name) else 1
        diagnostic_rank = 1 if _DIAGNOSTIC_OUTPUT_RE.search(name) and primary_rank else 0
        return (primary_rank, diagnostic_rank, result_rank, name.lower())

    return sorted(normalized, key=_priority)[:limit]


def _completed_work_payload(
    *,
    output_files: list[str],
) -> tuple[str, list[dict[str, str]]]:
    representative = _representative_output_files(output_files)
    items = [
        {
            "label": os.path.basename(path) or path,
            "path": path,
        }
        for path in representative
    ]
    if output_files:
        names = " ".join(os.path.basename(path).lower() for path in output_files)
        work_labels: list[str] = []
        if re.search(r"(cluster.*marker|marker.*cluster)", names):
            work_labels.append("cluster marker evidence")
        if re.search(r"(dotplot|heatmap)", names):
            work_labels.append("marker expression plots")
        if re.search(r"(dominance|cluster_by_sample|composition|proportion)", names):
            work_labels.append("sample composition and dominance checks")
        if re.search(r"(annotation|evidence_matrix)", names):
            work_labels.append("annotation evidence summary")
        if re.search(r"(clustered|umap|pca)", names):
            work_labels.append("clustering and dimensionality reduction")
        if re.search(r"(^|[_-])qc([_.-]|$)", names):
            work_labels.append("quality control results")
        if re.search(r"report", names):
            work_labels.append("results report")
        if work_labels:
            summary = f"Completed: {', '.join(work_labels[:4])}; generated {len(output_files)} artifacts."
        else:
            summary = f"Generated {len(output_files)} viewable artifacts."
    else:
        summary = "No viewable artifacts were registered for this run."
    return summary, items


def _task_result_verdict(*, is_validation_task: bool, new_key: str, result_text: str) -> str:
    del is_validation_task, new_key, result_text
    return "pending_review"


def _is_validation_task(node: dict[str, Any] | None, task_id: str) -> bool:
    task_context = " ".join(
        [
            task_id,
            _node_label(node, task_id),
            str((node or {}).get("scientific_question") or ""),
            str((node or {}).get("objective") or ""),
        ]
    ).lower()
    return bool(
        re.search(r"(validation|validate|review|robust|sci_navi_bsc_val|验证|复核|稳健性)", task_context)
    )


def _is_technical_prerequisite_task(node: dict[str, Any] | None, task_id: str) -> bool:
    node = node or {}
    explicit_flag = node.get("is_technical_prerequisite")
    if isinstance(explicit_flag, bool):
        return explicit_flag

    explicit_role = str(
        node.get("task_role")
        or node.get("scientific_role")
        or node.get("result_type")
        or ""
    ).strip().lower()
    if explicit_role in {"technical_prerequisite", "technical", "prerequisite"}:
        return True
    if explicit_role in {
        "analysis_result",
        "scientific_result",
        "scientific_assessment",
        "task_observation",
    }:
        return False

    # Classify the task by its primary identity, not incidental prerequisites
    # mentioned in its objective/instruction.  An annotation task that says it
    # consumes a completed QC object is still an analysis task.
    task_identity = " ".join(
        [
            task_id,
            _node_label(node, task_id),
        ]
    ).lower()
    return bool(
        re.search(
            r"(annotation[_ -]?input[_ -]?recovery|input[_ -]?chain|evidence[_ -]?chain[_ -]?recovery|"
            r"注释输入|输入链|证据链恢复|文件定位|读取失败|最小(?:可靠|注释)?输入包)",
            task_identity,
        )
        or re.search(
            r"(\bqc\b|quality control|data[_ -]?inventory|data[_ -]?readiness|metadata[_ -]?readiness|"
            r"data[_ -]?design[_ -]?audit|sample[_ -]?design[_ -]?resolution|"
            r"数据盘点|质量控制|质控|元信息条件|数据准备|数据设计审查|样本设计确认)",
            task_identity,
        )
    )


def _matching_finding_id(plan_data: dict[str, Any], statement: str) -> str:
    clean_statement = re.sub(r"\W+", "", str(statement or "").lower())
    if len(clean_statement) < 16:
        return ""
    ledger = plan_data.get("scientific_findings") if isinstance(plan_data.get("scientific_findings"), dict) else {}
    for finding in ledger.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        finding_statement = re.sub(r"\W+", "", str(finding.get("statement") or "").lower())
        if len(finding_statement) < 16:
            continue
        if clean_statement in finding_statement or finding_statement in clean_statement:
            return str(finding.get("id") or "").strip()
    return ""


def _build_task_scientific_result(
    *,
    project_path: str,
    node: dict[str, Any] | None,
    task_id: str,
    is_validation_task: bool,
    new_key: str,
    task_output: str,
    execution_summary: str,
    strategy: str,
    output_files: list[str],
    target_finding_id: str = "",
    verdict_override: str = "",
    answer_override: str = "",
) -> dict[str, Any]:
    answer_override = str(answer_override or "").strip()
    result_text = "\n".join(
        value for value in (task_output, strategy, answer_override, new_key) if str(value or "").strip()
    )
    partial_execution = bool(_PARTIAL_EXECUTION_RE.search("\n".join((result_text, execution_summary))))
    verdict = _task_result_verdict(
        is_validation_task=is_validation_task,
        new_key=new_key,
        result_text=result_text,
    )
    if verdict_override in {
        "supports",
        "challenges",
        "inconclusive",
        "new_finding",
        "technical_prerequisite",
        "pending_review",
    }:
        verdict = verdict_override
    verdict_labels = {
        "supports": "Supports the current finding",
        "challenges": "Challenges the current finding",
        "inconclusive": "Inconclusive",
        "new_finding": "New candidate finding",
        "technical_prerequisite": "Technical prerequisite",
        "pending_review": "Awaiting project-level review",
    }
    if partial_execution and not (answer_override or new_key):
        answer = "No final scientific conclusion has been reached."
    elif answer_override:
        answer = answer_override
    elif new_key:
        answer = new_key
    elif verdict == "technical_prerequisite":
        answer = "Technical prerequisites are complete; this task does not directly produce biological conclusions."
    elif is_validation_task:
        answer = "Validation is complete; its scientific implications require review against project evidence."
    else:
        answer = "The task is complete; its significance requires project-level review."

    limitations = _extract_result_limitations(task_output, strategy)
    if verdict == "inconclusive" and not limitations:
        limitations = ["The available outputs are insufficient to determine whether they support or challenge the target finding."]
    elif verdict == "technical_prerequisite" and not limitations:
        limitations = ["This task only completes technical prerequisites and should not directly update biological conclusions."]

    evidence: list[dict[str, Any]] = [
        {"kind": "statement", "summary": statement}
        for statement in _extract_result_evidence(task_output, strategy, new_key)
    ]
    evidence.extend(
        {
            "kind": "artifact",
            "label": os.path.basename(path) or path,
            "path": path,
            "source_task_id": task_id,
        }
        for path in _representative_output_files(output_files, limit=12)
    )
    completed_work_summary, completed_work = _completed_work_payload(
        output_files=output_files,
    )
    remaining_work_summary = (
        "Execution reached the turn limit. Final result organization, completion checks, and scientific interpretation remain unfinished."
        if partial_execution
        else ""
    )
    relation = {
        "supports": "supports",
        "challenges": "challenges",
        "inconclusive": "context",
        "new_finding": "new_candidate",
        "technical_prerequisite": "none",
        "pending_review": "none",
    }[verdict]
    impact_summaries = {
        "supports": "This task adds supporting evidence to the current finding.",
        "challenges": "This task adds challenging evidence; the project-level conclusion needs to be downgraded or revised.",
        "inconclusive": "This task is recorded as background evidence and does not yet change the current finding.",
        "new_finding": "This task yields a new candidate finding that still requires validation.",
        "technical_prerequisite": "This task supplies inputs for later analysis without directly updating scientific findings.",
        "pending_review": "This task provides task-level observations only; project-level findings require separate review.",
    }
    next_actions = {
        "supports": "Combine this evidence with other task results and review limitations and reproducibility.",
        "challenges": "Review the source of conflicting evidence and decide whether to revise, downgrade, or reject the finding.",
        "inconclusive": "Add samples, metadata, or independent validation to clarify the direction of the evidence.",
        "new_finding": "Design independent validation for this candidate finding, specifying sample-level evidence and limitations.",
        "technical_prerequisite": "Use these artifacts as resolved inputs for subsequent scientific analysis.",
        "pending_review": "Review these task results against the project goals and existing findings.",
    }
    next_action = (
        "Continue from the checkpoint to produce final results, verify completion criteria, and interpret the findings."
        if partial_execution
        else next_actions[verdict]
    )
    evidence_digest = _build_task_evidence_digest(
        project_path=project_path,
        task_id=task_id,
        output_files=output_files,
        task_output=task_output,
        direct_answer=answer,
        base_limitations=limitations,
    )
    evidence_claims = evidence_digest.get("evidence_claims") or []
    digest_limitations = evidence_digest.get("limitations") or []
    if digest_limitations:
        limitations = _first_unique([*limitations, *digest_limitations], 8)
    task_aim_status = (
        "partial"
        if partial_execution
        else "met"
        if answer and answer not in {
            "The task is complete; its significance requires project-level review.",
            "Validation is complete; its scientific implications require review against project evidence.",
        }
        else "inconclusive"
    )
    finding_eligibility = (
        "context_only"
        if verdict == "technical_prerequisite"
        else "candidate"
        if evidence_claims and task_aim_status == "met"
        else "none"
    )
    return {
        "schema_version": 5,
        "classification_revision": _TASK_RESULT_CLASSIFICATION_REVISION,
        "task_id": task_id,
        "task_uid": str((node or {}).get("task_uid") or task_id).strip(),
        "task_no": str((node or {}).get("task_no") or "").strip(),
        "task_title": str(
            (node or {}).get("task_title")
            or (node or {}).get("label")
            or task_id
        ).strip(),
        "question": str((node or {}).get("scientific_question") or (node or {}).get("objective") or "").strip(),
        "answer": answer,
        "direct_answer": answer,
        "task_aim_status": task_aim_status,
        "completion_state": "partial" if partial_execution else "complete",
        "completion_label": "Partially complete" if partial_execution else "Completed",
        "completed_work_summary": completed_work_summary,
        "completed_work": completed_work,
        "artifact_count": len(output_files),
        "remaining_work_summary": remaining_work_summary,
        "result_type": (
            "technical_prerequisite"
            if verdict == "technical_prerequisite"
            else "analysis_result"
        ),
        "verdict": verdict,
        "verdict_label": verdict_labels[verdict],
        "evidence": evidence[:20],
        "evidence_claims": evidence_claims,
        "evidence_digest": evidence_digest,
        "limitations": limitations,
        "artifacts": [item["path"] for item in completed_work],
        "relevant_artifacts": evidence_digest.get("relevant_artifacts") or [],
        "finding_eligibility": finding_eligibility,
        "finding_impact": {
            "finding_id": target_finding_id,
            "relation": relation,
            "summary": impact_summaries[verdict],
        },
        "next_action": next_action,
        "execution_summary": str(execution_summary or "").strip(),
        "completed_at": int(time.time() * 1000),
    }


def _resolve_output_file(project_path: str, output_file: str) -> str:
    raw = str(output_file or "").strip()
    if not raw:
        return ""
    if os.path.isabs(raw):
        return raw
    return os.path.join(project_path, *raw.replace("\\", "/").split("/"))


def _read_bounded_text(path: str, max_chars: int = 120_000) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(max_chars)
    except Exception:
        return ""


def _read_structured_task_result(
    project_path: str,
    output_files: list[str],
) -> tuple[dict[str, Any], str]:
    """Load a Worker-authored structured task result when one is available."""
    candidates = sorted(
        (
            str(rel_path or "").strip()
            for rel_path in output_files
            if str(rel_path or "").strip()
            and os.path.basename(str(rel_path or "")).lower()
            == "task_scientific_result.json"
        ),
        key=lambda path: path.lower(),
    )
    for rel_path in candidates:
        resolved = _resolve_output_file(project_path, rel_path)
        try:
            with open(resolved, "r", encoding="utf-8-sig") as handle:
                payload = json.load(handle)
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            return payload, rel_path
    return {}, ""


def _structured_result_answer(payload: dict[str, Any]) -> str:
    for key in (
        "direct_answer",
        "answer",
        "one_sentence_answer",
        "task_answer",
        "conclusion",
        "judgment",
    ):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return re.sub(r"\s+", " ", value).strip()[:700]
    return ""


def _structured_result_statements(value: Any, *, limit: int = 8) -> list[str]:
    items = value if isinstance(value, list) else [value]
    statements: list[str] = []
    for item in items:
        if isinstance(item, dict):
            statement = str(
                item.get("statement")
                or item.get("summary")
                or item.get("claim")
                or ""
            ).strip()
        else:
            statement = str(item or "").strip()
        statement = re.sub(r"\s+", " ", statement)
        if statement and statement not in statements:
            statements.append(statement[:900])
        if len(statements) >= limit:
            break
    return statements


def _relevant_task_outputs(output_files: list[str], *, limit: int = 12) -> list[str]:
    rows = list(
        dict.fromkeys(
            str(item or "").strip()
            for item in output_files
            if str(item or "").strip()
        )
    )

    def priority(path: str) -> tuple[int, str]:
        name = os.path.basename(path).lower()
        if _SUMMARY_OUTPUT_RE.search(name) and name.endswith((".md", ".txt")):
            return (0, name)
        if re.search(r"candidate.*evidence|evidence.*candidate", name):
            return (1, name)
        if re.search(r"top.*(?:signal|finding)", name):
            return (2, name)
        if _CONFOUNDING_OUTPUT_RE.search(name):
            return (3, name)
        if _EVIDENCE_TABLE_RE.search(name):
            return (4, name)
        if _PRIMARY_OUTPUT_RE.search(name):
            return (5, name)
        return (9, name)

    return sorted(rows, key=priority)[:limit]


def _float_or_none(value: Any) -> float | None:
    try:
        numeric = float(str(value or "").strip())
    except (TypeError, ValueError):
        return None
    if numeric != numeric:  # NaN
        return None
    return numeric


def _format_proportion(value: Any) -> str:
    numeric = _float_or_none(value)
    if numeric is None:
        return ""
    return f"{numeric * 100:.1f}%"


def _candidate_evidence_claims(
    *,
    project_path: str,
    task_id: str,
    output_file: str,
    limit: int = 8,
) -> list[dict[str, Any]]:
    resolved = _resolve_output_file(project_path, output_file)
    if not os.path.isfile(resolved) or not resolved.lower().endswith((".csv", ".tsv")):
        return []
    delimiter = "\t" if resolved.lower().endswith(".tsv") else ","
    rows: list[tuple[tuple[int, float, int], int, dict[str, str]]] = []
    try:
        with open(resolved, "r", encoding="utf-8-sig", errors="ignore", newline="") as handle:
            for row_number, raw in enumerate(csv.DictReader(handle, delimiter=delimiter), start=2):
                if not isinstance(raw, dict):
                    continue
                row = {
                    str(key or "").strip(): str(value or "").strip()
                    for key, value in raw.items()
                    if str(key or "").strip()
                }
                level = str(row.get("level") or "").strip().lower()
                level_rank = 0 if level == "major_cell_type" else 1 if "subtype" in level else 2
                effect = abs(
                    _float_or_none(
                        row.get("effect_proportion_difference_region1_minus_region2")
                        or row.get("max_minus_min_proportion")
                        or row.get("abs_range")
                    )
                    or 0.0
                )
                try:
                    evidence_rank = int(float(row.get("evidence_rank") or row_number))
                except (TypeError, ValueError):
                    evidence_rank = row_number
                rows.append(((level_rank, -effect, evidence_rank), row_number, row))
                if row_number >= 2_000:
                    break
    except OSError:
        return []
    rows.sort(key=lambda item: item[0])
    claim_pool: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for _sort_key, row_number, row in rows:
        group = str(
            row.get("cell_group")
            or row.get("major_cell_type")
            or row.get("annotation_name")
            or ""
        ).strip()
        comparison = str(row.get("comparison") or "").strip()
        level = str(row.get("level") or "").strip()
        dedupe_key = (level, group, comparison)
        if not group or dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        region_1 = str(row.get("region_1") or row.get("max_prop_region") or "").strip()
        region_2 = str(row.get("region_2") or row.get("min_prop_region") or "").strip()
        proportion_1 = _format_proportion(
            row.get("proportion_region_1") or row.get("max_proportion")
        )
        proportion_2 = _format_proportion(
            row.get("proportion_region_2") or row.get("min_proportion")
        )
        direction = str(row.get("direction") or "").strip()
        effect = str(
            row.get("effect_proportion_difference_region1_minus_region2")
            or row.get("max_minus_min_proportion")
            or row.get("abs_range")
            or ""
        ).strip()
        adjusted_p = str(
            row.get("p_adj_BH_all_tests")
            or row.get("p_adj_BH_within_level")
            or ""
        ).strip()
        statement_parts = [f"{group} ({level or 'result'})"]
        if region_1 and region_2 and proportion_1 and proportion_2:
            statement_parts.append(
                f"{region_1} {proportion_1} vs {region_2} {proportion_2}"
            )
        elif comparison:
            statement_parts.append(comparison)
        if direction:
            statement_parts.append(direction)
        if effect:
            statement_parts.append(f"Δ={effect}")
        if adjusted_p:
            statement_parts.append(f"BH-FDR={adjusted_p}")
        boundary = str(
            row.get("interpretation_boundary")
            or row.get("low_confidence_sensitivity_flag")
            or ""
        ).strip()
        claim = {
            "evidence_id": "",
            "kind": "quantitative_comparison",
            "statement": "; ".join(statement_parts)[:700],
            "source_artifact": output_file,
            "source_row": row_number,
            "metrics": {
                key: row.get(key)
                for key in (
                    "comparison",
                    "level",
                    "cell_group",
                    "region_1",
                    "region_2",
                    "proportion_region_1",
                    "proportion_region_2",
                    "effect_proportion_difference_region1_minus_region2",
                    "effect_log2_proportion_ratio_region1_over_region2",
                    "p_value",
                    "p_adj_BH_all_tests",
                    "direction",
                )
                if str(row.get(key) or "").strip()
            },
        }
        if boundary:
            claim["interpretation_boundary"] = boundary[:500]
        claim_pool.append(claim)

    # Preserve biological breadth before adding repeated pairwise comparisons.
    # Otherwise a single dominant population (for example B cells) can occupy
    # every slot and hide equally important epithelial or plasma signals.
    claims: list[dict[str, Any]] = []
    selected_groups: set[str] = set()
    for claim in claim_pool:
        group = str((claim.get("metrics") or {}).get("cell_group") or "").casefold()
        if not group or group in selected_groups:
            continue
        selected_groups.add(group)
        claims.append(claim)
        if len(claims) >= limit:
            break
    if len(claims) < limit:
        for claim in claim_pool:
            if claim in claims:
                continue
            claims.append(claim)
            if len(claims) >= limit:
                break
    for index, claim in enumerate(claims, start=1):
        claim["evidence_id"] = f"{task_id}:claim:{index}"
    return claims


def _build_task_evidence_digest(
    *,
    project_path: str,
    task_id: str,
    output_files: list[str],
    task_output: str,
    direct_answer: str,
    base_limitations: list[str],
) -> dict[str, Any]:
    relevant_artifacts = _relevant_task_outputs(output_files)
    evidence_claims: list[dict[str, Any]] = []
    limitations = list(base_limitations)
    summary_excerpts: list[str] = []
    structured_result, structured_result_path = _read_structured_task_result(
        project_path,
        output_files,
    )
    structured_answer = _structured_result_answer(structured_result)
    if structured_answer and structured_answer != direct_answer:
        summary_excerpts.append(structured_answer)
    for statement in _structured_result_statements(
        structured_result.get("evidence_claims"),
    ):
        evidence_claims.append(
            {
                "evidence_id": f"{task_id}:claim:{len(evidence_claims) + 1}",
                "kind": "task_statement",
                "statement": statement,
                "source_artifact": structured_result_path,
            }
        )
    limitations.extend(
        _structured_result_statements(structured_result.get("limitations"))
    )
    structured_artifacts = _structured_result_statements(
        structured_result.get("relevant_artifacts")
        or structured_result.get("key_artifacts")
        or structured_result.get("artifacts"),
        limit=12,
    )
    relevant_artifacts = _first_unique(
        [structured_result_path, *relevant_artifacts, *structured_artifacts],
        12,
    )

    evidence_tables = [
        path
        for path in relevant_artifacts
        if _EVIDENCE_TABLE_RE.search(os.path.basename(path))
        and str(path).lower().endswith((".csv", ".tsv"))
    ]
    for path in evidence_tables:
        evidence_claims.extend(
            _candidate_evidence_claims(
                project_path=project_path,
                task_id=task_id,
                output_file=path,
                limit=max(0, 8 - len(evidence_claims)),
            )
        )
        if len(evidence_claims) >= 8:
            break

    for output_file in relevant_artifacts:
        name = os.path.basename(output_file)
        resolved = _resolve_output_file(project_path, output_file)
        if _SUMMARY_OUTPUT_RE.search(name) and str(name).lower().endswith((".md", ".txt")):
            text = _read_bounded_text(resolved, max_chars=30_000)
            if text:
                report_answer = _extract_task_answer(text)
                if report_answer and report_answer != direct_answer:
                    summary_excerpts.append(report_answer[:700])
                limitations.extend(_extract_result_limitations(text, limit=5))
        if _CONFOUNDING_OUTPUT_RE.search(name) and str(name).lower().endswith((".md", ".txt")):
            text = _read_bounded_text(resolved, max_chars=8_000)
            for segment in text.splitlines():
                clean = re.sub(r"\s+", " ", segment).strip()
                if len(clean) < 12:
                    continue
                if re.fullmatch(
                    r"(?:sample/batch/cell-count balance|low-confidence sensitivity) check",
                    clean,
                    re.IGNORECASE,
                ):
                    continue
                if _CAVEAT_RE.search(clean) or re.search(
                    r"(low[- ]confidence|maximum.*change|batch|cannot separate|"
                    r"not independent|敏感性)",
                    clean,
                    re.IGNORECASE,
                ):
                    limitations.append(clean[:900])

    if not evidence_claims:
        for index, statement in enumerate(
            _extract_result_evidence(task_output, direct_answer, limit=5),
            start=1,
        ):
            evidence_claims.append(
                {
                    "evidence_id": f"{task_id}:claim:{index}",
                    "kind": "task_statement",
                    "statement": statement,
                    "source_artifact": "",
                }
            )

    return {
        "schema_version": 1,
        "direct_answer": str(direct_answer or "").strip(),
        "evidence_claims": evidence_claims[:8],
        "limitations": _first_unique(limitations, 8),
        "summary_excerpts": _first_unique(summary_excerpts, 3),
        "relevant_artifacts": relevant_artifacts,
    }


def _extract_report_answer_from_outputs(project_path: str, output_files: list[str]) -> str:
    structured_result, _structured_result_path = _read_structured_task_result(
        project_path,
        output_files,
    )
    structured_answer = _structured_result_answer(structured_result)
    if structured_answer:
        return structured_answer

    report_paths = sorted(
        (
            _resolve_output_file(project_path, rel_path)
            for rel_path in output_files
            if _SUMMARY_OUTPUT_RE.search(os.path.basename(str(rel_path or "")))
        ),
        key=lambda path: os.path.basename(path).lower(),
    )
    inline_answer_re = re.compile(
        r"^(?:[-*•]\s*)?(?:一句话任务回答|一句话任务答案|一句话回答|"
        r"任务回答|任务答案|one[- ]sentence answer|task answer|answer)\s*[:：]\s*(.+)$",
        re.IGNORECASE,
    )
    heading_re = re.compile(
        r"^#{1,6}\s*(?:一句话任务回答|一句话任务答案|一句话回答|任务回答|"
        r"任务答案|一句话结论|结论|one[- ]sentence answer|answer|verdict)\s*$",
        re.IGNORECASE,
    )
    for path in report_paths:
        if not os.path.isfile(path) or not path.lower().endswith((".md", ".txt")):
            continue
        lines = _read_bounded_text(path).splitlines()
        for line in lines:
            match = inline_answer_re.match(line.strip())
            if match:
                answer = re.sub(r"\s+", " ", match.group(1)).strip()
                if answer:
                    return answer[:500]
        for index, line in enumerate(lines):
            if not heading_re.match(line.strip()):
                continue
            for candidate in lines[index + 1 : index + 5]:
                clean = re.sub(r"^[-*•\s]+", "", candidate).strip()
                if clean and not clean.startswith("#"):
                    return clean[:500]
    return ""


def _extract_historical_worker_answer(
    project_path: str,
    task_id: str,
    node: dict[str, Any] | None = None,
) -> str:
    """Recover a Worker's final one-line answer when legacy latest_result omitted it."""
    history_dir = os.path.join(project_path, ".biolab", "sessions", "worker_chat")
    if not task_id or not os.path.isdir(history_dir):
        return ""
    node = node or {}
    anchors = [
        task_id,
        re.sub(r"\s+", " ", str(node.get("instruction") or "")).strip()[:160],
        re.sub(r"\s+", " ", str(node.get("scientific_question") or "")).strip()[:120],
    ]
    anchors = [anchor for anchor in anchors if len(anchor) >= 12]
    try:
        history_paths = sorted(
            (
                os.path.join(history_dir, name)
                for name in os.listdir(history_dir)
                if name.lower().endswith(".jsonl")
            ),
            key=lambda path: os.path.getmtime(path),
            reverse=True,
        )[:20]
    except OSError:
        return ""
    for path in history_paths:
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as handle:
                for raw_line in handle:
                    if not re.search(
                        r"一句话(?:任务)?(?:回答|答案)",
                        raw_line,
                    ):
                        continue
                    try:
                        payload = json.loads(raw_line)
                    except Exception:
                        continue
                    if str(payload.get("role") or "").strip().lower() != "worker":
                        continue
                    content = str(payload.get("content") or "")
                    if anchors and not any(
                        anchor in raw_line or anchor in content for anchor in anchors
                    ):
                        continue
                    answer = _extract_task_answer(content)
                    if answer:
                        return answer[:500]
        except OSError:
            continue
    return ""


def _first_unique(items: list[str], limit: int) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        value = str(item or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
        if len(result) >= limit:
            break
    return result


def _genes_from_top_gene_line(line: str, limit: int = 6) -> list[str]:
    _, _, tail = str(line or "").partition(":")
    genes: list[str] = []
    for chunk in tail.split(";"):
        match = re.search(r"\b([A-Za-z][A-Za-z0-9.-]{1,20})\s*\(", chunk.strip())
        if match:
            genes.append(match.group(1))
    return _first_unique(genes, limit)


def _extract_de_rows_from_markdown(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in str(text or "").splitlines():
        clean = line.strip()
        if not clean.startswith("| TC_vs_"):
            continue
        cells = [cell.strip().strip("`") for cell in clean.strip("|").split("|")]
        if len(cells) < 7:
            continue
        try:
            rows.append(
                {
                    "comparison": cells[0],
                    "n_sig_adj_0_05": int(str(cells[4]).replace(",", "")),
                    "n_sig_TC_up": int(str(cells[5]).replace(",", "")),
                    "n_sig_TC_down": int(str(cells[6]).replace(",", "")),
                }
            )
        except Exception:
            continue
    return rows


def _extract_de_rows_from_csv(path: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                comparison = str(row.get("comparison") or "").strip()
                if not comparison.startswith("TC_vs_"):
                    continue
                try:
                    rows.append(
                        {
                            "comparison": comparison,
                            "n_sig_adj_0_05": int(float(str(row.get("n_sig_adj_0_05") or "0"))),
                            "n_sig_TC_up": int(float(str(row.get("n_sig_TC_up") or "0"))),
                            "n_sig_TC_down": int(float(str(row.get("n_sig_TC_down") or "0"))),
                        }
                    )
                except Exception:
                    continue
    except Exception:
        return []
    return rows


def _extract_de_finding_from_outputs(project_path: str, output_files: list[str]) -> str:
    de_rows: list[dict[str, Any]] = []
    up_genes: list[str] = []
    reference_genes: list[str] = []
    saw_epithelial_de_summary = False

    for rel_path in output_files:
        path = _resolve_output_file(project_path, rel_path)
        if not path or not os.path.isfile(path):
            continue
        lower_name = os.path.basename(path).lower()
        if lower_name.endswith(".csv") and "summary" in lower_name and "de" in lower_name:
            de_rows.extend(_extract_de_rows_from_csv(path))
            continue
        if not lower_name.endswith((".md", ".txt")):
            continue
        text = _read_bounded_text(path)
        if not text:
            continue
        if re.search(r"(differential expression|差异表达|findmarkers|tc[_ ]vs)", text, re.IGNORECASE):
            saw_epithelial_de_summary = True
            de_rows.extend(_extract_de_rows_from_markdown(text))
            for line in text.splitlines():
                if "Top TC-up genes:" in line:
                    up_genes.extend(_genes_from_top_gene_line(line))
                elif "Top TC-down" in line or "reference-up genes:" in line:
                    reference_genes.extend(_genes_from_top_gene_line(line))

    if not de_rows or not saw_epithelial_de_summary:
        return ""

    rows_by_comparison: dict[str, dict[str, Any]] = {}
    for row in de_rows:
        comparison = str(row.get("comparison") or "").strip()
        if comparison and comparison not in rows_by_comparison:
            rows_by_comparison[comparison] = row
    de_rows = list(rows_by_comparison.values())[:8]
    comparisons = [str(row.get("comparison") or "").replace("_", " ") for row in de_rows]
    sig_counts = [int(row.get("n_sig_adj_0_05") or 0) for row in de_rows if int(row.get("n_sig_adj_0_05") or 0) > 0]
    up_total = sum(int(row.get("n_sig_TC_up") or 0) for row in de_rows)
    down_total = sum(int(row.get("n_sig_TC_down") or 0) for row in de_rows)
    up_genes = _first_unique(up_genes, 8)
    reference_genes = _first_unique(reference_genes, 8)
    if not comparisons or not sig_counts or not (up_genes or reference_genes):
        return ""

    comparison_text = ", ".join(comparisons[:4])
    count_text = ", ".join(str(item) for item in sig_counts[:4])
    direction_text = ""
    if up_total or down_total:
        direction_text = f"; overall, {up_total} genes are upregulated in TC and {down_total} in reference/adjacent groups"
    gene_text = ""
    if up_genes:
        gene_text += f"Prominent TC upregulation: {'/'.join(up_genes[:6])}"
    if reference_genes:
        gene_text += ("; " if gene_text else "") + f"Prominent reference/adjacent signals: {'/'.join(reference_genes[:6])}"
    return (
        f"Epithelial/tumor-associated cells show extensive differential expression in {comparison_text}, "
        f"with approximately {count_text} significant genes per comparison{direction_text}. "
        f"{gene_text}, suggesting substantial transcriptional remodeling between tumor-core epithelial states and adjacent/distant tissues."
    )


def _annotation_group(annotation: str) -> str:
    text = str(annotation or "").lower()
    if any(token in text for token in ("urothelial", "epithelial", "上皮")):
        return "Urothelial"
    if any(token in text for token in ("t cell", "regulatory t", "cytotoxic", "nk", "gamma-delta", "helper")):
        return "T/NK"
    if "b cell" in text or "naive b" in text:
        return "B"
    if "plasma" in text:
        return "Plasma cells"
    if any(token in text for token in ("macrophage", "monocyte", "neutrophil", "granulocyte", "myeloid")):
        return "Myeloid"
    if any(token in text for token in ("fibroblast", "stromal")):
        return "Fibroblast/stromal"
    if "endothelial" in text:
        return "Endothelial"
    if any(token in text for token in ("smooth muscle", "mural")):
        return "Smooth muscle/pericytes"
    if "mast" in text:
        return "Mast cells"
    return ""


def _extract_annotation_finding_from_outputs(project_path: str, output_files: list[str]) -> str:
    annotation_paths: list[str] = []
    for rel_path in output_files:
        path = _resolve_output_file(project_path, rel_path)
        if os.path.isfile(path) and os.path.basename(path).lower() == "celltype_annotation_table.tsv":
            annotation_paths.append(path)
    if not annotation_paths:
        return ""

    rows: list[dict[str, str]] = []
    try:
        with open(annotation_paths[0], "r", encoding="utf-8", errors="ignore", newline="") as f:
            reader = csv.DictReader(f, delimiter="\t")
            for row in reader:
                if isinstance(row, dict):
                    rows.append({str(k or ""): str(v or "") for k, v in row.items()})
    except Exception:
        return ""

    annotations = [str(row.get("annotation") or "").strip() for row in rows if str(row.get("annotation") or "").strip()]
    if not annotations:
        return ""
    groups = _first_unique([_annotation_group(item) for item in annotations], 8)
    high = sum(1 for row in rows if str(row.get("confidence") or "").strip().lower() == "high")
    medium = sum(1 for row in rows if str(row.get("confidence") or "").strip().lower() == "medium")
    low = sum(1 for row in rows if str(row.get("confidence") or "").strip().lower() == "low")
    top_annotations = _first_unique(annotations, 6)
    confidence_text = f"{high} high-confidence annotations"
    if medium:
        confidence_text += f", {medium} moderate-confidence annotations"
    if low:
        confidence_text += f", {low} low-confidence/tentative annotations"
    group_text = ", ".join(groups) if groups else "major immune, epithelial, and stromal cells"
    example_text = ", ".join(top_annotations[:4])
    return (
        f"Major cell types have been annotated for {len(annotations)} clusters, covering {group_text}, with "
        f"{confidence_text}. Representative labels include {example_text}, providing an annotation basis for subsequent analyses of tumor-distance-related cell composition, state differences, and cell interactions."
    )


def _completion_percent(*, plan_data: dict[str, Any], has_key_meaning: bool) -> int:
    nodes = [node for node in (plan_data.get("nodes") or []) if isinstance(node, dict)]
    if not nodes:
        return 0
    done_count = sum(1 for node in nodes if str(node.get("status") or "").strip().lower() in _DONE_STATUSES)
    base = round((done_count / max(1, len(nodes))) * 70)
    if not has_key_meaning:
        return min(80, base)
    if done_count >= len(nodes):
        return 100
    return min(95, max(80, base + 20))


def _completion_label(percent: int, has_key_meaning: bool) -> str:
    if has_key_meaning and percent >= 100:
        return "The objective has yielded a key biological finding ready for presentation."
    if has_key_meaning:
        return "A key biological finding exists; further validation or refinement is needed."
    if percent >= 70:
        return "Most analysis materials are ready, but a key biological finding has not yet been articulated."
    return "The objective is still in progress; there is not yet enough evidence for a key biological finding."


def _science_completion_label(stage: str, percent: int) -> str:
    label = _DISCOVERY_STAGE_LABELS.get(stage, "Scientific discovery progress")
    if stage == "meaning":
        return f"A key biological finding has been identified. Discovery progress: approximately {percent}%."
    if stage == "validation":
        return f"Discovery is in validation planning. Progress: approximately {percent}%."
    if stage == "limitations":
        return f"Discovery is in limitations review. Progress: approximately {percent}%."
    if stage == "next_question":
        return "The current discovery cycle is complete. The next scientific question can begin."
    return f"{label}. Progress: approximately {percent}%."


def _next_discovery_stage(current_stage: str, has_key_meaning: bool) -> str:
    if not has_key_meaning:
        return "meaning"
    normalized = str(current_stage or "").strip().lower()
    if normalized not in _DISCOVERY_STAGE_ORDER:
        return "validation"
    index = _DISCOVERY_STAGE_ORDER.index(normalized)
    return _DISCOVERY_STAGE_ORDER[min(index + 1, len(_DISCOVERY_STAGE_ORDER) - 1)]


def _objective_for_stage(stage: str, previous_objective: str, key_meaning: str) -> str:
    if stage == "validation":
        return "Validate the robustness of the current finding and check whether sample bias, unequal cell counts, or contamination drive it."
    if stage == "limitations":
        return "Review limitations, confounders, and evidence strength for the current finding."
    if stage == "next_question":
        return "Propose the next testable scientific question based on the current finding."
    if stage == "meaning":
        return previous_objective or "Identify the key biological significance of the latest results."
    return previous_objective or key_meaning or "Continue the scientific investigation."


def _append_objective_history(
    existing: dict[str, Any],
    *,
    previous_objective: str,
    previous_stage: str,
    previous_stage_label: str,
    previous_completion: int,
) -> list[dict[str, Any]]:
    history = existing.get("objective_history") if isinstance(existing.get("objective_history"), list) else []
    history = [item for item in history if isinstance(item, dict)]
    previous_objective = str(previous_objective or "").strip()
    if not previous_objective:
        return history[-12:]
    last = history[-1] if history else {}
    if (
        isinstance(last, dict)
        and str(last.get("objective") or "").strip() == previous_objective
        and str(last.get("discovery_stage") or "").strip() == str(previous_stage or "").strip()
    ):
        return history[-12:]
    history.append(
        {
            "objective": previous_objective,
            "discovery_stage": previous_stage or "meaning",
            "discovery_stage_label": previous_stage_label or _DISCOVERY_STAGE_LABELS.get(previous_stage, previous_stage),
            "completion_percent": previous_completion,
            "archived_at": int(time.time() * 1000),
        }
    )
    return history[-12:]


def _extract_gene_group(key_meaning: str, prefix: str) -> str:
    # Accept historical Chinese summaries as well as new English summaries.
    aliases = {"TC 侧突出上调": "Prominent TC upregulation:",
               "参考/邻近侧突出": "Prominent reference/adjacent signals:"}
    alternatives = "|".join(re.escape(value) for value in (prefix, aliases.get(prefix, prefix)))
    pattern = rf"(?:{alternatives})\s*([^，。；;,]+)"
    match = re.search(pattern, key_meaning)
    return match.group(1).strip() if match else ""


def _science_followups_for_stage(stage: str, key_meaning: str) -> list[str]:
    tc_genes = _extract_gene_group(key_meaning, "TC 侧突出上调")
    ref_genes = _extract_gene_group(key_meaning, "参考/邻近侧突出")
    if stage == "validation":
        items = [
            "Review the difference by sample, not just by cell, to check for single-sample effects or unequal cell counts.",
            "Use module scores or pathway enrichment for TC-upregulated genes to assess tumor epithelial states, stress, or inflammatory programs.",
            "Check whether reference/adjacent signals reflect genuine immune composition, plasma-cell admixture, or ambient RNA.",
        ]
        if tc_genes:
            items[1] = f"Use module scores or pathway enrichment for TC-upregulated genes {tc_genes} to assess tumor epithelial states, stress, or inflammatory programs."
        if ref_genes:
            items[2] = f"Check whether reference/adjacent signals for {ref_genes} reflect genuine immune composition, plasma-cell admixture, or ambient RNA."
        return items
    if stage == "limitations":
        return [
            "Distinguish cell-level DE from sample-level reproducibility; do not mistake cell-count imbalances for biological differences.",
            "Review epithelial/tumor cell selection and assess whether reference-group immunoglobulin signals reflect cell-type contamination.",
            "Record evidence strength, counterexamples, and additional validation figures required for the conclusion.",
        ]
    if stage == "next_question":
        return [
            "Split the finding into 2-3 testable hypotheses, such as tumor-core epithelial states, adjacent immune/plasma-cell signals, or distance gradients.",
            "Choose the strongest hypothesis for the next analysis and specify required tables, figures, and decision criteria.",
            "Prepare the final scientific narrative: findings, evidence, limitations, and next experiments or external validation.",
        ]
    return ["Identify concrete findings from the latest result tables before validation and limitations review."]


def _next_step_for_stage(stage: str, key_meaning: str) -> str:
    followups = _science_followups_for_stage(stage, key_meaning)
    if stage == "validation":
        return "Validate this finding: " + "; ".join(followups)
    if stage == "limitations":
        return "Review this finding's limitations: " + "; ".join(followups)
    if stage == "next_question":
        return "Proceed to the next scientific question: " + "; ".join(followups)
    return "Ask the Specialist to read the latest result tables and explain what was found and its biological significance."


def _select_validation_dependency_node(plan_data: dict[str, Any]) -> str:
    nodes = [node for node in (plan_data.get("nodes") or []) if isinstance(node, dict)]
    if not nodes:
        return ""
    scored: list[tuple[int, str]] = []
    for node in nodes:
        node_id = str(node.get("id") or "").strip()
        if not node_id:
            continue
        text = " ".join(
            str(node.get(key) or "")
            for key in ("id", "label", "instruction", "description", "execution_summary", "output_dir")
        ).lower()
        score = 0
        if "celltype_specific_de_epithelial" in text:
            score += 80
        if "epithelial" in text or "上皮" in text:
            score += 35
        if "differential" in text or "_de" in text or "差异表达" in text:
            score += 35
        if str(node.get("status") or "").strip().lower() in _DONE_STATUSES:
            score += 10
        if score:
            scored.append((score, node_id))
    if scored:
        scored.sort(reverse=True)
        return scored[0][1]
    return str(nodes[-1].get("id") or "").strip()


def _proposed_validation_branch_nodes(dependency_id: str, key_meaning: str) -> list[dict[str, Any]]:
    dependency_list = [dependency_id] if dependency_id else []
    tc_genes = _extract_gene_group(key_meaning, "TC 侧突出上调") or "SPINK1/FABP4/HPGD/S100A2/ATF3/AREG"
    ref_genes = _extract_gene_group(key_meaning, "参考/邻近侧突出") or "DLEU7/SYT1/TMEM45A/KCNMB2-AS1/IGSF1/MARCHF1"
    contract_base = {
        "contract_version": 4,
        "planner_mode": {
            "role": "science_task_planner",
            "source": "finding_summary",
            "can_execute": False,
            "user_confirmation_required": True,
        },
        "execution_mode": {
            "role": "task_card_executor",
            "preflight_required": True,
            "can_execute_after_user_confirmation": True,
        },
    }
    branches = [
        {
            "id": "sample_level_validation",
            "label": "Sample-level Validation",
            "node_type": "planner_generated_validation_task",
            "status": "proposed",
            "worker_type": "scRNAseqSeurat",
            "dependencies": dependency_list,
            "scientific_question": "Are TC versus adjacent/distant epithelial differences stable across samples, rather than driven by one sample or unequal cell counts?",
            "objective": "Validate sample-level reproducibility and effect stability of the key finding.",
            "inputs": [
                "Completed differential expression results for epithelial/tumor-associated cells",
                "sample_id / condition / distance_group in metadata",
                "Epithelial/tumor-associated cell subset or its Seurat object",
            ],
            "method_hint": "Prefer sample aggregation, pseudobulk, or per-sample effect checks. Do not interpret significance solely from cell counts.",
            "instruction": (
                "Review TC versus adjacent/distant differences at sample level for single-sample effects, "
                "unequal cell counts, or pseudoreplication. Export sample-level effect tables and a validation summary."
            ),
            "expected_outputs": [
                "outputs/sample_level_validation/sample_level_effects.csv",
                "outputs/sample_level_validation/sample_level_validation_report.md",
            ],
            "completion_criteria": [
                "Identify each sample or group's contribution to the key difference.",
                "Explain whether the finding still supports stable differences across samples.",
                "Record whether evidence is strengthened, weakened, or inconclusive in finding_summary_update.",
            ],
            "block_conditions": [
                "sample_id or an alternative sample field was not found.",
                "The current DE results or epithelial/tumor-associated cell subset were not found.",
                "Too few comparable samples are available for sample-level review.",
            ],
            "required_packages": [
                {"name": "Seurat", "language": "r", "required": True, "reason": "Read and aggregate the current Seurat object."},
            ],
            "required_skills": [],
            "required_tools": [
                {"name": "Rscript", "required": True, "reason": "Run sample-level Seurat/R validation."},
            ],
            **contract_base,
        },
        {
            "id": "pathway_signature_validation",
            "label": "Pathway / Signature Validation",
            "node_type": "planner_generated_validation_task",
            "status": "proposed",
            "worker_type": "scRNAseqSeurat",
            "dependencies": dependency_list,
            "scientific_question": "Do TC-upregulated genes form interpretable tumor epithelial, stress, inflammatory, or metabolic programs?",
            "objective": "Validate the biological programs of key upregulated genes using state scores, pathway enrichment, or signature scoring.",
            "inputs": [
                f"Candidate TC-upregulated genes: {tc_genes}",
                "Epithelial/tumor-associated expression matrix or Seurat object",
                "Group information for TC, adjacent, and distant tissues",
            ],
            "method_hint": "Use AddModuleScore, pathway enrichment, signature scoring, or marker stability checks.",
            "instruction": (
                f"Use module scores, pathway enrichment, or signature scoring for TC-upregulated genes {tc_genes} "
                "to assess tumor epithelial states, stress, inflammation, or metabolic remodeling."
            ),
            "expected_outputs": [
                "outputs/pathway_signature_validation/signature_scores.csv",
                "outputs/pathway_signature_validation/pathway_signature_report.md",
            ],
            "completion_criteria": [
                "Explain the main states or pathways associated with TC-upregulated genes.",
                "Compare signature/module scores across TC, adjacent, and distant groups.",
                "Explain how this evidence affects the key finding in finding_summary_update.",
            ],
            "block_conditions": [
                "The candidate gene expression matrix or Seurat object was not found.",
                "Too few candidate genes match the data to form a stable signature.",
                "No usable grouping field is available.",
            ],
            "required_packages": [
                {"name": "Seurat", "language": "r", "required": True, "reason": "Compute module/signature scores."},
                {"name": "clusterProfiler", "language": "r", "required": False, "reason": "Optional pathway enrichment implementation."},
            ],
            "required_skills": [],
            "required_tools": [
                {"name": "Rscript", "required": True, "reason": "Run R/Seurat state validation."},
            ],
            **contract_base,
        },
        {
            "id": "contamination_ambient_check",
            "label": "Contamination / Ambient Check",
            "node_type": "planner_generated_validation_task",
            "status": "proposed",
            "worker_type": "scRNAseqSeurat",
            "dependencies": dependency_list,
            "scientific_question": "Do prominent reference/adjacent signals represent genuine tissue states, immune composition, plasma-cell admixture, or ambient RNA?",
            "objective": "Assess confounding risks and evidence strength for adjacent/reference signals.",
            "inputs": [
                f"Candidate reference/adjacent signals: {ref_genes}",
                "Cell-type annotations, marker tables, and expression matrix",
                "Epithelial/tumor-associated cell selection rules",
            ],
            "method_hint": "Check immunoglobulin/plasma-cell markers, cell-label consistency, ambient RNA risk, and epithelial selection boundaries.",
            "instruction": (
                f"Check whether reference/adjacent signals for {ref_genes} reflect genuine adjacent tissue states, immune composition, "
                "plasma-cell admixture, or ambient RNA. Report confounding risks and evidence strength."
            ),
            "expected_outputs": [
                "outputs/contamination_ambient_check/ambient_marker_check.csv",
                "outputs/contamination_ambient_check/contamination_ambient_report.md",
            ],
            "completion_criteria": [
                "List major confounders and supporting or contradicting evidence.",
                "Assess whether reference/adjacent signals can be interpreted as genuine biological differences.",
                "Record caveats and next-step recommendations in finding_summary_update.",
            ],
            "block_conditions": [
                "Cell-type annotations or marker evidence were not found.",
                "Expression information for candidate reference/adjacent genes was not found.",
                "Epithelial/tumor-associated cell selection records are missing.",
            ],
            "required_packages": [
                {"name": "Seurat", "language": "r", "required": True, "reason": "Review expression, markers, and cell identities."},
            ],
            "required_skills": [],
            "required_tools": [
                {"name": "Rscript", "required": True, "reason": "Check for contamination and admixture."},
            ],
            **contract_base,
        },
    ]
    branches.append(
        {
            "id": "finding_synthesis",
            "label": "Finding Synthesis",
            "node_type": "planner_generated_validation_task",
            "status": "proposed",
            "worker_type": "bioinformatician",
            "dependencies": [node["id"] for node in branches],
            "scientific_question": "After integrating validation evidence, how should the finding be stated, and what are its evidence strength and limitations?",
            "objective": "Integrate validation branches into a final finding, limitations, and recommendations for next experiments.",
            "inputs": [
                "Sample-level validation results",
                "Pathway/state validation results",
                "Confounding/contamination review results",
                "Current finding_summary",
            ],
            "method_hint": "Compare evidence across validation branches, identifying support, weakening evidence, uncertainty, and follow-up experiments.",
            "instruction": (
                "Integrate sample-level, state/pathway, and confounding checks into a final finding summary: "
                "core conclusion, evidence strength, limitations, counterexamples, and next experiments."
            ),
            "expected_outputs": [
                "outputs/finding_synthesis/final_finding_summary.md",
            ],
            "completion_criteria": [
                "Provide the final key_biological_meaning.",
                "List evidence strength, limitations, counterexamples, and next experiments.",
                "Update finding_summary and state whether the current objective is complete or proceeds to the next question.",
            ],
            "block_conditions": [
                "At least one key validation branch is incomplete.",
                "Validation results lack a readable report or structured summary.",
            ],
            "required_packages": [],
            "required_skills": [],
            "required_tools": [],
            **contract_base,
        }
    )
    return branches


def generate_finding_validation_branches(project_path: str) -> tuple[dict[str, Any] | None, int]:
    """Create at most one formal validation card and persist the full roadmap.

    Future analyses remain roadmap candidates until the current formal card has
    completed. Calling this function again after completion materializes only
    the next candidate, using all completed rolling cards as dependencies.
    """
    project_path = str(project_path or "").strip()
    if not project_path:
        return None, 0
    plan_data = load_plan_json(project_path)
    if not isinstance(plan_data, dict):
        return None, 0
    summary = _read_existing_summary(project_path)
    key_meaning = str(summary.get("key_biological_meaning") or "").strip()
    if not key_meaning:
        return plan_data, 0
    nodes = plan_data.get("nodes")
    if not isinstance(nodes, list):
        nodes = []
        plan_data["nodes"] = nodes
    node_map = {
        str(node.get("id") or "").strip(): node
        for node in nodes
        if isinstance(node, dict) and str(node.get("id") or "").strip()
    }
    existing_ids = set(node_map)
    dependency_id = _select_validation_dependency_node(plan_data)
    proposed_nodes = _proposed_validation_branch_nodes(dependency_id, key_meaning)
    candidate_ids = [str(node.get("id") or "").strip() for node in proposed_nodes]
    done_statuses = {"success", "succeeded", "completed", "done"}
    open_statuses = {
        "proposed",
        "accepted",
        "idle",
        "queued",
        "running",
        "error",
        "blocked",
        "waiting-approval",
    }
    completed_ids = [
        candidate_id
        for candidate_id in candidate_ids
        if candidate_id in node_map
        and str(node_map[candidate_id].get("status") or "").strip().lower() in done_statuses
    ]
    active_id = next(
        (
            candidate_id
            for candidate_id in candidate_ids
            if candidate_id in node_map
            and str(node_map[candidate_id].get("status") or "").strip().lower() in open_statuses
        ),
        "",
    )
    if not active_id:
        active_id = next(
            (
                str(node.get("id") or "").strip()
                for node in nodes
                if isinstance(node, dict)
                and str(node.get("node_type") or "") == "planner_generated_validation_task"
                and str(node.get("status") or "").strip().lower() in open_statuses
            ),
            "",
        )
    added = 0
    if not active_id:
        next_node = next(
            (
                node
                for node in proposed_nodes
                if str(node.get("id") or "").strip() not in existing_ids
            ),
            None,
        )
        if isinstance(next_node, dict):
            next_node = json.loads(json.dumps(next_node, ensure_ascii=False))
            next_id = str(next_node.get("id") or "").strip()
            prior_completed = [candidate_id for candidate_id in candidate_ids if candidate_id in completed_ids]
            if next_id == candidate_ids[-1]:
                next_node["dependencies"] = prior_completed
            else:
                next_node["dependencies"] = list(
                    dict.fromkeys(([dependency_id] if dependency_id else []) + prior_completed)
                )
            previous_result = (
                node_map[prior_completed[-1]].get("task_scientific_result")
                if prior_completed and isinstance(node_map[prior_completed[-1]].get("task_scientific_result"), dict)
                else {}
            )
            if previous_result:
                basis = "; ".join(
                    value
                    for value in (
                        str(previous_result.get("verdict_label") or previous_result.get("verdict") or "").strip(),
                        str(previous_result.get("answer") or "").strip(),
                        str(previous_result.get("next_action") or "").strip(),
                    )
                    if value
                )
                next_node["planning_basis"] = {
                    "mode": "result_driven_rolling",
                    "based_on_task_ids": prior_completed,
                    "latest_result": previous_result,
                    "generated_at": int(time.time() * 1000),
                }
                if basis:
                    next_node["rationale"] = (
                        str(next_node.get("rationale") or "").strip()
                        + f" Rolling plan basis: {basis}"
                    ).strip()
            nodes.append(next_node)
            node_map[next_id] = next_node
            existing_ids.add(next_id)
            active_id = next_id
            added = 1

    now_ms = int(time.time() * 1000)
    previous_plan = summary.get("validation_branch_plan") if isinstance(summary.get("validation_branch_plan"), dict) else {}
    roadmap_items = []
    for index, candidate in enumerate(proposed_nodes):
        candidate_id = str(candidate.get("id") or "").strip()
        if candidate_id in completed_ids:
            state = "completed"
        elif candidate_id == active_id:
            state = "current"
        else:
            state = "upcoming"
        roadmap_items.append(
            {
                "candidate_id": candidate_id,
                "label": str(candidate.get("label") or candidate_id).strip(),
                "scientific_question": str(candidate.get("scientific_question") or "").strip(),
                "objective": str(candidate.get("objective") or "").strip(),
                "order": index + 1,
                "state": state,
            }
        )
    summary = dict(summary)
    summary["validation_branch_plan"] = {
        "schema_version": 1,
        "mode": "rolling",
        "revision": int(previous_plan.get("revision") or 0) + (1 if added else 0),
        "source_node_id": dependency_id,
        "branch_node_ids": candidate_ids[:-1],
        "synthesis_node_id": candidate_ids[-1],
        "active_task_card_id": active_id,
        "completed_task_card_ids": completed_ids,
        "roadmap": roadmap_items,
        "planner_mode": "science_task_planner",
        "execution_mode": "task_card_executor",
        "user_confirmation_required": True,
        "task_card_contract_version": 5,
        "updated_at": now_ms,
    }
    if active_id:
        summary["next_step"] = (
            f"Only task card {active_id} was generated. Complete it and review actual results before deciding the next step."
        )
    else:
        summary["next_step"] = "The validation plan is complete. Synthesize the evidence and decide whether to proceed to the next question."
    summary["updated_at"] = now_ms
    plan_data["finding_summary"] = summary
    _write_summary_file(project_path, summary)
    save_plan_json(project_path, plan_data)
    return plan_data, added


def advance_finding_summary(project_path: str) -> dict[str, Any] | None:
    """Advance the scientific-discovery card without creating or running task nodes."""
    project_path = str(project_path or "").strip()
    if not project_path:
        return None
    plan_data = load_plan_json(project_path)
    if not isinstance(plan_data, dict):
        return None
    if ensure_plan_task_identities(plan_data, project_path=project_path):
        save_plan_json(project_path, plan_data)
    existing = _read_existing_summary(project_path)
    if not existing:
        return None
    key_meaning = str(existing.get("key_biological_meaning") or "").strip()
    previous_stage = str(existing.get("discovery_stage") or "").strip() or "meaning"
    previous_stage_label = str(existing.get("discovery_stage_label") or "").strip()
    previous_objective = str(existing.get("current_objective") or "").strip()
    try:
        previous_completion = int(existing.get("completion_percent") or 0)
    except Exception:
        previous_completion = 0
    stage = _next_discovery_stage(previous_stage, bool(key_meaning))
    next_step = _next_step_for_stage(stage, key_meaning)
    completion = _DISCOVERY_STAGE_PROGRESS.get(stage, previous_completion)
    current_objective = _objective_for_stage(stage, previous_objective, key_meaning)
    updated = dict(existing)
    updated.update(
        {
            "schema_version": max(2, int(updated.get("schema_version") or 1)),
            "current_objective": current_objective,
            "objective_history": _append_objective_history(
                existing,
                previous_objective=previous_objective,
                previous_stage=previous_stage,
                previous_stage_label=previous_stage_label,
                previous_completion=previous_completion,
            ),
            "completion_percent": completion,
            "completion_label": _science_completion_label(stage, completion),
            "discovery_stage": stage,
            "discovery_stage_label": _DISCOVERY_STAGE_LABELS.get(stage, stage),
            "science_followups": _science_followups_for_stage(stage, key_meaning),
            "next_step": next_step,
            "updated_at": int(time.time() * 1000),
        }
    )
    plan_data["finding_summary"] = updated
    ensure_project_scientific_findings(project_path, plan_data, updated)
    save_plan_json(project_path, plan_data)
    _write_summary_file(project_path, updated)
    return updated


def record_task_finding_summary(
    *,
    project_path: str,
    task_id: str,
    task_output: str = "",
    execution_summary: str = "",
    strategy: str = "",
    output_files: list[str] | None = None,
    worker_type: str = "",
    result_digest: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Record a successful Worker's task-level result package.

    Worker output never creates or changes project-level scientific findings.
    That decision belongs to a separate project-level review.
    """
    project_path = str(project_path or "").strip()
    task_id = str(task_id or "").strip()
    if not project_path or not task_id:
        return None

    plan_data = load_plan_json(project_path)
    if not isinstance(plan_data, dict):
        return None

    nodes = [node for node in (plan_data.get("nodes") or []) if isinstance(node, dict)]
    node = next((item for item in nodes if str(item.get("id") or "") == task_id), None)
    existing = _read_existing_summary(project_path)
    previous_percent = int(existing.get("completion_percent") or 0) if str(existing.get("completion_percent") or "").isdigit() else 0
    normalized_output_files = existing_project_file_refs(project_path, output_files or [])
    is_validation_task = _is_validation_task(node, task_id)
    is_technical_task = _is_technical_prerequisite_task(node, task_id)
    report_answer = _extract_report_answer_from_outputs(project_path, normalized_output_files)
    partial_execution = bool(
        _PARTIAL_EXECUTION_RE.search("\n".join((str(task_output or ""), str(execution_summary or ""))))
    )
    worker_explicit_answer = (
        "" if partial_execution else _extract_explicit_task_answer(task_output)
    )
    worker_task_answer = "" if partial_execution else _extract_task_answer(task_output)
    task_observation = ""
    if not is_technical_task:
        task_observation = (
            _extract_key_meaning(task_output, execution_summary, strategy)
            or _extract_annotation_finding_from_outputs(project_path, normalized_output_files)
            or _extract_de_finding_from_outputs(project_path, normalized_output_files)
        )
    current_ledger = (
        plan_data.get("scientific_findings")
        if isinstance(plan_data.get("scientific_findings"), dict)
        else {}
    )
    active_finding_id = str(current_ledger.get("active_finding_id") or "").strip()
    active_finding = next(
        (
            finding
            for finding in (current_ledger.get("findings") or [])
            if isinstance(finding, dict)
            and str(finding.get("id") or "").strip() == active_finding_id
        ),
        None,
    )
    key_biological_meaning = str(
        (active_finding or {}).get("biological_significance")
        or (active_finding or {}).get("statement")
        or ""
    ).strip()
    has_key = bool(key_biological_meaning)
    completion = _completion_percent(plan_data=plan_data, has_key_meaning=has_key)
    if completion < previous_percent and has_key:
        completion = previous_percent

    task_scientific_result = _build_task_scientific_result(
        project_path=project_path,
        node=node,
        task_id=task_id,
        is_validation_task=is_validation_task,
        new_key=task_observation,
        task_output=task_output,
        execution_summary=execution_summary,
        strategy=strategy,
        output_files=normalized_output_files,
        target_finding_id="",
        verdict_override=(
            "technical_prerequisite" if is_technical_task else "pending_review"
        ),
        answer_override=(
            ""
            if partial_execution
            else (
                worker_explicit_answer
                or report_answer
                or worker_task_answer
                or task_observation
            )
        ),
    )
    reviewed_digest = result_digest if isinstance(result_digest, dict) else {}
    if reviewed_digest:
        reviewed_answer = str(reviewed_digest.get("direct_answer") or "").strip()
        reviewed_goal = str(reviewed_digest.get("goal_status") or "needs_review").strip().lower()
        reviewed_limitations = [
            str(item).strip()
            for item in list(reviewed_digest.get("limitations") or [])[:8]
            if str(item).strip()
        ]
        reviewed_evidence: list[dict[str, Any]] = []
        for index, item in enumerate(list(reviewed_digest.get("evidence") or [])[:12], start=1):
            if not isinstance(item, dict):
                continue
            claim = str(item.get("claim") or "").strip()
            source = str(item.get("source") or "").strip()
            if not claim or not source:
                continue
            reviewed_evidence.append(
                {
                    "evidence_id": f"{task_id}:review:{index}",
                    "kind": "task_statement",
                    "statement": claim,
                    "source_artifact": source,
                    "selector": str(item.get("selector") or "").strip(),
                }
            )
        task_scientific_result.update(
            {
                "result_id": str(reviewed_digest.get("result_id") or "").strip(),
                "answer": reviewed_answer,
                "direct_answer": reviewed_answer,
                "key_observations": [
                    str(item).strip()
                    for item in list(reviewed_digest.get("key_observations") or [])[:8]
                    if str(item).strip()
                ],
                "task_aim_status": reviewed_goal,
                "completion_state": (
                    "complete"
                    if reviewed_goal == "met"
                    else ("partial" if reviewed_goal == "partially_met" else "incomplete")
                ),
                "completion_label": (
                    "Completed"
                    if reviewed_goal == "met"
                    else ("Partially complete" if reviewed_goal == "partially_met" else "Result review required")
                ),
                "evidence_claims": reviewed_evidence,
                "limitations": reviewed_limitations,
                "finding_eligibility": (
                    "candidate" if reviewed_goal == "met" and reviewed_evidence else "none"
                ),
                "next_action": str(reviewed_digest.get("next_step") or "").strip(),
                "result_review": dict(reviewed_digest),
            }
        )
        task_scientific_result["evidence_digest"] = {
            "schema_version": 2,
            "direct_answer": reviewed_answer,
            "evidence_claims": reviewed_evidence,
            "limitations": reviewed_limitations,
            "summary_excerpts": list(task_scientific_result.get("key_observations") or [])[:3],
            "relevant_artifacts": normalized_output_files[:12],
        }
        statement_evidence = [
            {
                "kind": "statement",
                "summary": item["statement"],
                "path": item["source_artifact"],
                "selector": item.get("selector") or "",
            }
            for item in reviewed_evidence
        ]
        artifact_evidence = [
            item
            for item in list(task_scientific_result.get("evidence") or [])
            if isinstance(item, dict) and item.get("kind") == "artifact"
        ]
        task_scientific_result["evidence"] = [*statement_evidence, *artifact_evidence][:20]
    task_update = {
        "task_id": task_id,
        "task_uid": str((node or {}).get("task_uid") or task_id).strip(),
        "task_no": str((node or {}).get("task_no") or "").strip(),
        "task_title": str(
            (node or {}).get("task_title") or _node_label(node, task_id)
        ).strip(),
        "task_label": _node_label(node, task_id),
        "worker_type": str(worker_type or "").strip(),
        "new_key_biological_meaning": "",
        "task_answer": task_scientific_result.get("answer"),
        "completion_before": previous_percent,
        "completion_after": completion,
        "supporting_outputs": normalized_output_files[:12],
        "task_scientific_result": task_scientific_result,
        "updated_at": int(time.time() * 1000),
    }
    updates = existing.get("task_updates") if isinstance(existing.get("task_updates"), list) else []
    updates = [item for item in updates if isinstance(item, dict)]
    updates = [item for item in updates if str(item.get("task_id") or "") != task_id]
    updates.append(task_update)
    updates = updates[-30:]

    summary = {
        "schema_version": 2,
        "current_objective": _infer_current_objective(plan_data, existing),
        "key_biological_meaning": key_biological_meaning,
        "completion_percent": _DISCOVERY_STAGE_PROGRESS["meaning"] if has_key else completion,
        "completion_label": (
            _science_completion_label("meaning", _DISCOVERY_STAGE_PROGRESS["meaning"])
            if has_key
            else _completion_label(completion, has_key)
        ),
        "discovery_stage": "meaning" if has_key else "pending",
        "discovery_stage_label": _DISCOVERY_STAGE_LABELS["meaning"] if has_key else "Awaiting interpretation",
        "science_followups": _science_followups_for_stage("meaning" if has_key else "pending", key_biological_meaning),
        "next_step": (
            "Continue validation, limitations review, and next experiments for this finding."
            if has_key
            else "Review completed task results at the project level."
        ),
        "last_task_update": task_update,
        "task_updates": updates,
        "updated_at": int(time.time() * 1000),
    }

    if node is not None:
        node["finding_summary"] = task_update
        node["task_scientific_result"] = task_scientific_result
    plan_data["finding_summary"] = summary
    ensure_project_scientific_findings(project_path, plan_data, summary)
    summary = plan_data["finding_summary"]
    save_plan_json(project_path, plan_data)
    _write_summary_file(project_path, summary)
    return summary


def reconcile_project_finding_summary(project_path: str) -> tuple[dict[str, Any] | None, bool]:
    """Backfill missing scientific summaries from completed task result logs.

    Stale task-state reconciliation can mark a node successful after the worker
    has already stopped. In that path the normal completion hook may not have
    recorded the per-node finding summary, so repair it deterministically from
    latest_result.json and verified output files.
    """
    project_path = str(project_path or "").strip()
    if not project_path:
        return None, False
    plan_data = load_plan_json(project_path)
    if not isinstance(plan_data, dict):
        return None, False

    changed = False
    for node in plan_data.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        if str(node.get("status") or "").strip().lower() not in _DONE_STATUSES:
            continue
        existing_result = node.get("task_scientific_result") if isinstance(node.get("task_scientific_result"), dict) else {}
        if (
            isinstance(node.get("finding_summary"), dict)
            and int(existing_result.get("schema_version") or 0) >= 5
            and int(existing_result.get("classification_revision") or 0)
            >= _TASK_RESULT_CLASSIFICATION_REVISION
        ):
            continue
        task_id = str(node.get("id") or "").strip()
        if not task_id:
            continue
        latest_paths = [
            task_result_path(project_path, task_id, ensure_parent=False),
            os.path.join(project_path, "logs", task_id, "latest_result.json"),
        ]
        latest: dict[str, Any] = {}
        for latest_path in latest_paths:
            try:
                with open(latest_path, "r", encoding="utf-8") as f:
                    payload = json.load(f)
                latest = payload if isinstance(payload, dict) else {}
                break
            except Exception:
                continue
        latest_status = str(latest.get("status") or "").strip().lower()
        if latest_status and latest_status not in _DONE_STATUSES:
            continue
        output_files = latest.get("output_files") if isinstance(latest.get("output_files"), list) else node.get("outputs")
        output_files = existing_project_file_refs(project_path, output_files or [])
        existing_node_update = node.get("finding_summary") if isinstance(node.get("finding_summary"), dict) else {}
        task_output = str(
            latest.get("task_output")
            or latest.get("summary")
            or latest.get("message")
            or existing_node_update.get("new_key_biological_meaning")
            or ""
        )
        execution_summary = str(latest.get("execution_summary") or node.get("execution_summary") or "")
        strategy = str(latest.get("strategy") or "")
        if existing_node_update:
            is_technical_task = _is_technical_prerequisite_task(node, task_id)
            report_answer = _extract_report_answer_from_outputs(project_path, output_files)
            historical_worker_answer = _extract_historical_worker_answer(
                project_path,
                task_id,
                node,
            )
            new_key = ""
            if not is_technical_task:
                new_key = (
                    _extract_key_meaning(task_output, execution_summary, strategy)
                    or _extract_annotation_finding_from_outputs(project_path, output_files)
                    or _extract_de_finding_from_outputs(project_path, output_files)
                )
            partial_execution = bool(
                _PARTIAL_EXECUTION_RE.search(
                    "\n".join((str(task_output or ""), str(execution_summary or "")))
                )
            )
            is_validation_task = _is_validation_task(node, task_id)
            verdict_override = (
                "technical_prerequisite"
                if is_technical_task
                else "pending_review"
            )
            task_result = _build_task_scientific_result(
                project_path=project_path,
                node=node,
                task_id=task_id,
                is_validation_task=is_validation_task,
                new_key=new_key,
                task_output=task_output,
                execution_summary=execution_summary,
                strategy=strategy,
                output_files=output_files,
                target_finding_id="",
                verdict_override=verdict_override,
                answer_override=(
                    ""
                    if partial_execution
                    else (
                        report_answer
                        or historical_worker_answer
                        or new_key
                        or _extract_task_answer(task_output)
                    )
                ),
            )
            node["task_scientific_result"] = task_result
            existing_node_update["new_key_biological_meaning"] = ""
            existing_node_update["task_answer"] = task_result.get("answer")
            existing_node_update["task_scientific_result"] = task_result
            finding_summary = (
                plan_data.get("finding_summary")
                if isinstance(plan_data.get("finding_summary"), dict)
                else {}
            )
            if str((finding_summary.get("last_task_update") or {}).get("task_id") or "") == task_id:
                finding_summary["last_task_update"] = existing_node_update
            for update in finding_summary.get("task_updates") or []:
                if isinstance(update, dict) and str(update.get("task_id") or "") == task_id:
                    update["new_key_biological_meaning"] = ""
                    update["task_answer"] = task_result.get("answer")
                    update["task_scientific_result"] = task_result
            ensure_project_scientific_findings(project_path, plan_data, finding_summary)
            save_plan_json(project_path, plan_data)
            changed = True
            continue
        summary = record_task_finding_summary(
            project_path=project_path,
            task_id=task_id,
            task_output=task_output,
            execution_summary=execution_summary,
            strategy=strategy,
            output_files=output_files,
            worker_type=str(node.get("worker_type") or ""),
        )
        if isinstance(summary, dict):
            changed = True
            plan_data = load_plan_json(project_path)
            if not isinstance(plan_data, dict):
                return summary, True
    return plan_data, changed
