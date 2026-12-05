from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any

from backend.services.biolab.workspace.workspace_state_service import (
    load_workspace_document,
    save_workspace_document,
)

FINDINGS_REL_PATH = os.path.join(".biolab", "scientific_findings.json")
LEGACY_SUMMARY_REL_PATH = os.path.join(".biolab", "finding_summary.json")
FINDINGS_SCHEMA_VERSION = 2
_FINDING_STATUSES = {"candidate", "supported", "challenged", "inconclusive", "retired"}
_FINDING_CONFIDENCE = {"low", "medium", "high"}

_SECTION_DEFINITIONS = [
    ("cell_identity", "Cell atlas and annotation", "Describe major cell populations, annotation evidence, and uncertain populations."),
    ("composition", "Cell composition and spatial variation", "Organize cell composition findings across samples, conditions, or spatial locations."),
    ("cell_state", "Cell states and molecular programs", "Organize findings on differential expression, module scores, pathways, and cell states."),
    ("microenvironment", "Microenvironment and cell interactions", "Organize immune, stromal, contamination-review, and cell communication findings."),
    ("quality", "Data quality and analysis limitations", "Record QC, batches, replicates, confounders, and methodological limitations."),
    ("other", "Other scientific findings", "Uncategorized scientific findings worth preserving and investigating."),
]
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
_SCIENTIFIC_SIGNAL_RE = re.compile(
    r"(发现|提示|表明|结果说明|说明(?:了)?[^。]{0,80}(?:细胞|肿瘤|免疫|上皮|基因|通路|状态|差异)|"
    r"富集|降低|升高|差异|梯度|重塑|"
    r"细胞类型注释|主要细胞类型|cell.?type annotation|"
    r"finding|suggest|indicat|enrich|deplet|increase|decrease|differ|gradient|remodel)",
    re.IGNORECASE,
)


def scientific_findings_path(project_path: str) -> str:
    return os.path.join(str(project_path or ""), FINDINGS_REL_PATH)


def _read_findings_file(project_path: str) -> dict[str, Any]:
    path = scientific_findings_path(project_path)
    try:
        payload = load_workspace_document(
            project_path,
            "scientific_findings",
            legacy_path=path,
        )
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_findings_file(project_path: str, payload: dict[str, Any]) -> None:
    save_workspace_document(
        project_path,
        "scientific_findings",
        payload,
        compatibility_paths=[scientific_findings_path(project_path)],
    )


def _write_legacy_summary_file(project_path: str, summary: dict[str, Any]) -> None:
    path = os.path.join(str(project_path or ""), LEGACY_SUMMARY_REL_PATH)
    save_workspace_document(
        project_path,
        "finding_summary",
        summary,
        compatibility_paths=[path],
    )


def _clean_text(value: Any, *, limit: int = 1000) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _is_scientific_statement(statement: str) -> bool:
    text = _clean_text(statement, limit=4000)
    return bool(text and not _NON_FINDING_RE.search(text) and _SCIENTIFIC_SIGNAL_RE.search(text))


def _stable_finding_id(task_id: str, statement: str) -> str:
    clean_task = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(task_id or "").strip()).strip("._")
    if clean_task:
        return f"finding_{clean_task}"[:100]
    digest = hashlib.sha1(statement.encode("utf-8")).hexdigest()[:12]
    return f"finding_{digest}"


def _topic_for_text(*values: Any) -> str:
    text = " ".join(_clean_text(value, limit=3000).lower() for value in values)
    if re.search(r"(annotation|cell.?type|marker|cluster|注释|细胞类型|细胞图谱)", text):
        return "cell_identity"
    if re.search(r"(composition|proportion|fraction|distance|spatial|比例|组成|距离|空间)", text):
        return "composition"
    if re.search(r"(cell.?state|differential|pathway|module.?score|signature|expression|状态|差异表达|通路|基因集)", text):
        return "cell_state"
    if re.search(r"(interaction|communication|microenvironment|ambient|contamination|immune|stroma|互作|通讯|微环境|污染|免疫|基质)", text):
        return "microenvironment"
    if re.search(r"(quality|qc|batch|doublet|replicate|bias|limitation|质控|批次|双细胞|重复|偏倚|局限)", text):
        return "quality"
    return "other"


def _confidence_for_text(statement: str) -> str:
    text = statement.lower()
    if re.search(r"(低置信|待定|tentative|uncertain|不确定)", text):
        return "low"
    if re.search(r"(验证|稳健|robust|replicat|高置信)", text):
        return "high"
    return "medium"


def _caveats_for_text(statement: str) -> list[str]:
    text = statement.lower()
    caveats: list[str] = []
    if re.search(r"(低置信|待定|tentative|uncertain|不确定)", text):
        caveats.append("This finding includes moderate/low-confidence or tentative annotations; additional markers and independent evidence are needed.")
    if re.search(r"(显著|差异表达|differential)", text):
        caveats.append("Distinguish cell-level significance from sample-level reproducibility to avoid pseudoreplication.")
    return caveats


def _string_list(value: Any, *, limit: int = 20) -> list[str]:
    if not isinstance(value, list):
        value = [value] if _clean_text(value) else []
    rows: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = _clean_text(item, limit=800)
        if not text or text in seen:
            continue
        seen.add(text)
        rows.append(text)
        if len(rows) >= limit:
            break
    return rows


def _evidence_from_update(finding_id: str, update: dict[str, Any], statement: str) -> dict[str, Any]:
    task_id = _clean_text(update.get("task_id"), limit=120)
    return {
        "evidence_id": f"{finding_id}:{task_id or 'project_summary'}",
        "task_id": task_id,
        "task_label": _clean_text(update.get("task_label"), limit=240),
        "worker_type": _clean_text(update.get("worker_type"), limit=120),
        "relation": "supports",
        "summary": statement,
        "supporting_outputs": _string_list(update.get("supporting_outputs"), limit=20),
        "created_at": int(update.get("updated_at") or time.time() * 1000),
    }


def _is_validation_update(update: dict[str, Any]) -> bool:
    text = " ".join(
        _clean_text(update.get(key), limit=400).lower()
        for key in ("task_id", "task_label")
    )
    return bool(re.search(r"(validation|validate|review|robust|sci_navi_bsc_val|验证|复核|稳健性)", text))


def _validation_relation(statement: str) -> tuple[str, str, str]:
    text = statement.lower()
    if re.search(r"(不支持|削弱|不稳健|未复现|相反|contradict|not support|not robust|failed to replicate)", text):
        return "challenges", "challenged", "low"
    if re.search(r"(仍不确定|证据不足|inconclusive|uncertain)", text):
        return "context", "inconclusive", "medium"
    if re.search(r"(支持|稳健|一致|复现|validated|supported|robust|consistent|replicat)", text):
        return "supports", "supported", "high"
    return "context", "candidate", "medium"


def _attach_validation_evidence(
    finding: dict[str, Any],
    *,
    update: dict[str, Any],
    statement: str,
    followups: list[str],
) -> bool:
    finding_id = str(finding.get("id") or "").strip()
    evidence = _evidence_from_update(finding_id, update, statement)
    relation, status, confidence = _validation_relation(statement)
    evidence["relation"] = relation
    evidence_rows = [row for row in finding.get("evidence") or [] if isinstance(row, dict)]
    evidence_by_id = {str(row.get("evidence_id") or ""): row for row in evidence_rows}
    changed = evidence_by_id.get(evidence["evidence_id"]) != evidence
    evidence_by_id[evidence["evidence_id"]] = evidence
    next_values = {
        "evidence": list(evidence_by_id.values())[-20:],
        "status": status,
        "confidence": confidence,
        "follow_up_questions": _string_list(followups, limit=8),
        "source_task_ids": _string_list(
            [*(finding.get("source_task_ids") or []), update.get("task_id")],
            limit=20,
        ),
        "updated_at": int(update.get("updated_at") or time.time() * 1000),
    }
    if relation == "challenges":
        next_values["caveats"] = _string_list(
            [*(finding.get("caveats") or []), statement],
            limit=12,
        )
    for key, value in next_values.items():
        if finding.get(key) != value:
            finding[key] = value
            changed = True
    return changed


def _upsert_finding(
    findings: list[dict[str, Any]],
    *,
    update: dict[str, Any],
    statement: str,
    followups: list[str],
) -> tuple[str, bool]:
    task_id = _clean_text(update.get("task_id"), limit=120)
    finding_id = _stable_finding_id(task_id, statement)
    existing = next((row for row in findings if str(row.get("id") or "") == finding_id), None)
    now = int(update.get("updated_at") or time.time() * 1000)
    topic = _topic_for_text(update.get("task_label"), statement)
    evidence = _evidence_from_update(finding_id, update, statement)
    if existing is None:
        findings.append(
            {
                "id": finding_id,
                "title": _clean_text(update.get("task_label"), limit=240) or statement[:80],
                "statement": statement,
                "biological_significance": "",
                "topic": topic,
                "report_section": topic,
                "status": "candidate",
                "confidence": _confidence_for_text(statement),
                "evidence": [evidence],
                "caveats": _caveats_for_text(statement),
                "follow_up_questions": _string_list(followups, limit=8),
                "related_finding_ids": [],
                "source_task_ids": [task_id] if task_id else [],
                "created_at": now,
                "updated_at": now,
            }
        )
        return finding_id, True

    changed = False
    for key, value in {
        "title": _clean_text(update.get("task_label"), limit=240) or existing.get("title") or statement[:80],
        "statement": statement,
        "topic": topic,
        "report_section": topic,
        "confidence": _confidence_for_text(statement),
        "follow_up_questions": _string_list(followups, limit=8),
        "caveats": _string_list([*(existing.get("caveats") or []), *_caveats_for_text(statement)], limit=12),
        "updated_at": now,
    }.items():
        if existing.get(key) != value:
            existing[key] = value
            changed = True
    evidence_rows = [row for row in existing.get("evidence") or [] if isinstance(row, dict)]
    evidence_by_id = {str(row.get("evidence_id") or ""): row for row in evidence_rows}
    if evidence_by_id.get(evidence["evidence_id"]) != evidence:
        evidence_by_id[evidence["evidence_id"]] = evidence
        existing["evidence"] = list(evidence_by_id.values())[-20:]
        changed = True
    source_ids = _string_list([*(existing.get("source_task_ids") or []), task_id], limit=20)
    if existing.get("source_task_ids") != source_ids:
        existing["source_task_ids"] = source_ids
        changed = True
    return finding_id, changed


def _report_outline(findings: list[dict[str, Any]]) -> dict[str, Any]:
    sections: list[dict[str, Any]] = []
    for section_id, title, purpose in _SECTION_DEFINITIONS:
        finding_ids = [
            str(row.get("id") or "")
            for row in findings
            if str(row.get("report_section") or row.get("topic") or "other") == section_id
        ]
        if not finding_ids:
            continue
        sections.append(
            {
                "id": section_id,
                "title": title,
                "purpose": purpose,
                "finding_ids": finding_ids,
            }
        )
    return {
        "title": "Scientific findings synthesis",
        "sections": sections,
        "recommended_order": [section["id"] for section in sections],
        "updated_at": max([int(row.get("updated_at") or 0) for row in findings] or [0]),
    }


def apply_project_finding_decision(
    project_path: str,
    plan_data: dict[str, Any],
    decision: dict[str, Any] | None,
) -> tuple[dict[str, Any], bool, str]:
    """Apply one evidence-bound project finding decision.

    Worker task results are evidence inputs only.  This is the sole path that
    creates or changes project-level scientific findings.
    """
    decision = decision if isinstance(decision, dict) else {}
    action = _clean_text(decision.get("action"), limit=24).lower() or "none"
    ledger, normalized = ensure_project_scientific_findings(project_path, plan_data)
    if action == "none":
        return ledger, normalized, "no_scientific_finding"
    if action not in {"create", "update"}:
        return ledger, normalized, "invalid_action"

    nodes_by_id = {
        str(node.get("id") or "").strip(): node
        for node in (plan_data.get("nodes") or [])
        if isinstance(node, dict) and str(node.get("id") or "").strip()
    }
    requested_source_ids = _string_list(decision.get("source_task_ids"), limit=20)
    source_ids = [task_id for task_id in requested_source_ids if task_id in nodes_by_id]
    scientific_source_ids = [
        task_id
        for task_id in source_ids
        if isinstance(nodes_by_id[task_id].get("task_scientific_result"), dict)
        and str(
            nodes_by_id[task_id]["task_scientific_result"].get("result_type") or ""
        ).strip()
        != "technical_prerequisite"
    ]
    if not scientific_source_ids:
        return ledger, normalized, "no_scientific_task_evidence"

    statement = _clean_text(decision.get("statement"), limit=3000)
    significance = _clean_text(decision.get("biological_significance"), limit=3000)
    if not _is_scientific_statement(statement):
        return ledger, normalized, "invalid_scientific_statement"

    findings = [row for row in ledger.get("findings") or [] if isinstance(row, dict)]
    requested_id = re.sub(
        r"[^a-zA-Z0-9_.-]+",
        "_",
        _clean_text(decision.get("finding_id"), limit=100),
    ).strip("._")
    if requested_id and not requested_id.startswith("finding_"):
        requested_id = f"finding_{requested_id}"
    finding_id = requested_id[:100]
    existing = next(
        (row for row in findings if str(row.get("id") or "") == finding_id),
        None,
    )
    if action == "update" and existing is None:
        return ledger, normalized, "target_finding_not_found"
    if action == "create":
        finding_id = finding_id or _stable_finding_id(scientific_source_ids[0], statement)
        existing = next(
            (row for row in findings if str(row.get("id") or "") == finding_id),
            None,
        )

    now_ms = int(time.time() * 1000)
    status = _clean_text(decision.get("status"), limit=32).lower()
    status = status if status in _FINDING_STATUSES else "candidate"
    confidence = _clean_text(decision.get("confidence"), limit=24).lower()
    confidence = confidence if confidence in _FINDING_CONFIDENCE else "medium"
    title = _clean_text(decision.get("title"), limit=240) or statement[:80]
    caveats = _string_list(decision.get("caveats"), limit=12)
    followups = _string_list(decision.get("follow_up_questions"), limit=12)
    evidence_summary = _clean_text(decision.get("evidence_summary"), limit=3000) or statement

    evidence_rows = [
        row for row in ((existing or {}).get("evidence") or []) if isinstance(row, dict)
    ]
    evidence_by_id = {
        str(row.get("evidence_id") or ""): row for row in evidence_rows
    }
    for task_id in source_ids:
        node = nodes_by_id[task_id]
        result = (
            node.get("task_scientific_result")
            if isinstance(node.get("task_scientific_result"), dict)
            else {}
        )
        outputs = _string_list(
            result.get("artifacts")
            or [
                item.get("path")
                for item in (result.get("evidence") or [])
                if isinstance(item, dict) and item.get("path")
            ],
            limit=20,
        )
        evidence_by_id[f"{finding_id}:{task_id}"] = {
            "evidence_id": f"{finding_id}:{task_id}",
            "task_id": task_id,
            "task_label": _clean_text(node.get("label"), limit=240),
            "worker_type": _clean_text(node.get("worker_type"), limit=120),
            "relation": (
                "challenges"
                if status == "challenged"
                else "context"
                if task_id not in scientific_source_ids
                else "supports"
            ),
            "summary": evidence_summary,
            "supporting_outputs": outputs,
            "created_at": int(result.get("completed_at") or now_ms),
        }

    topic = _clean_text(decision.get("topic"), limit=64)
    known_topics = {item[0] for item in _SECTION_DEFINITIONS}
    topic = topic if topic in known_topics else _topic_for_text(title, statement, significance)
    next_finding = {
        **(existing or {}),
        "id": finding_id,
        "title": title,
        "statement": statement,
        "biological_significance": significance,
        "topic": topic,
        "report_section": topic,
        "status": status,
        "confidence": confidence,
        "evidence": list(evidence_by_id.values())[-20:],
        "caveats": caveats,
        "follow_up_questions": followups,
        "related_finding_ids": _string_list(
            (existing or {}).get("related_finding_ids"),
            limit=20,
        ),
        "source_task_ids": _string_list(
            [*((existing or {}).get("source_task_ids") or []), *source_ids],
            limit=20,
        ),
        "created_at": int((existing or {}).get("created_at") or now_ms),
        "updated_at": now_ms,
        "authored_by": "project_review",
    }
    if existing is None:
        findings.append(next_finding)
    else:
        existing.clear()
        existing.update(next_finding)

    findings.sort(key=lambda row: int(row.get("updated_at") or 0), reverse=True)
    next_ledger = {
        "schema_version": FINDINGS_SCHEMA_VERSION,
        "active_finding_id": "" if status == "retired" else finding_id,
        "finding_count": len(findings),
        "findings": findings,
        "report_outline": _report_outline(findings),
        "question_prompts": ledger.get("question_prompts") or [
            "What direct evidence, counterevidence, and limitations apply to this finding?",
            "Which findings can be combined into a Results subsection?",
            "What validation is still needed to turn this candidate finding into a robust conclusion?",
        ],
        "updated_at": now_ms,
    }
    plan_data["scientific_findings"] = next_ledger
    normalized_ledger, _ = ensure_project_scientific_findings(
        project_path,
        plan_data,
    )
    return normalized_ledger, True, "applied"


# Compatibility alias for callers that read older project-history records.
apply_sci_navi_finding_decision = apply_project_finding_decision


def ensure_project_scientific_findings(
    project_path: str,
    plan_data: dict[str, Any],
    finding_summary: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Normalize the project scientific-findings ledger.

    Task summaries are deliberately not promoted into findings here.  The legacy
    finding_summary is a compatibility mirror; the ledger is authoritative.
    """
    project_path = str(project_path or "").strip()
    summary = finding_summary if isinstance(finding_summary, dict) else plan_data.get("finding_summary")
    summary = summary if isinstance(summary, dict) else {}
    ledger = plan_data.get("scientific_findings")
    if not isinstance(ledger, dict):
        ledger = _read_findings_file(project_path)
    findings = [row for row in ledger.get("findings") or [] if isinstance(row, dict)]
    changed = not isinstance(plan_data.get("scientific_findings"), dict)

    active_finding_id = str(ledger.get("active_finding_id") or "").strip()

    findings.sort(key=lambda row: int(row.get("updated_at") or 0), reverse=True)
    if active_finding_id and not any(str(row.get("id") or "") == active_finding_id for row in findings):
        active_finding_id = ""
    if not active_finding_id and findings:
        active_finding_id = str(
            next(
                (
                    row.get("id")
                    for row in findings
                    if str(row.get("status") or "").strip().lower() != "retired"
                ),
                "",
            )
            or ""
        )
    next_ledger = {
        "schema_version": FINDINGS_SCHEMA_VERSION,
        "active_finding_id": active_finding_id,
        "finding_count": len(findings),
        "findings": findings,
        "report_outline": _report_outline(findings),
        "question_prompts": [
            "What direct evidence, counterevidence, and limitations apply to this finding?",
            "Which findings can be combined into a Results subsection?",
            "What validation is still needed to turn this candidate finding into a robust conclusion?",
        ],
        # An empty ledger is valid project state. Keep its version stable instead
        # of turning every read into a new scientific update.
        "updated_at": max(
            [int(row.get("updated_at") or 0) for row in findings]
            or [int(ledger.get("updated_at") or 0)]
        ),
    }
    comparable_old = json.loads(json.dumps(ledger, ensure_ascii=False)) if ledger else {}
    comparable_new = json.loads(json.dumps(next_ledger, ensure_ascii=False))
    for payload in (comparable_old, comparable_new):
        outline = payload.get("report_outline")
        if isinstance(outline, dict):
            outline.pop("updated_at", None)
    if comparable_old != comparable_new:
        changed = True
    plan_data["scientific_findings"] = next_ledger
    if summary or findings:
        summary = dict(summary)
        summary["schema_version"] = max(3, int(summary.get("schema_version") or 1))
        summary["active_finding_id"] = active_finding_id
        summary["finding_count"] = len(findings)
        active_finding = next(
            (row for row in findings if str(row.get("id") or "") == active_finding_id),
            None,
        )
        if isinstance(active_finding, dict):
            significance = _clean_text(active_finding.get("biological_significance"), limit=3000)
            # Compatibility mirror only: the active finding remains authoritative.
            summary["key_biological_meaning"] = significance or _clean_text(
                active_finding.get("statement"),
                limit=3000,
            )
            if str(summary.get("discovery_stage") or "").strip() in {"", "pending"}:
                summary["discovery_stage"] = "meaning"
                summary["discovery_stage_label"] = "Key finding identified"
                summary["completion_percent"] = max(
                    65,
                    int(summary.get("completion_percent") or 0),
                )
                summary["completion_label"] = "A key biological finding has been identified and awaits further validation."
                summary["next_step"] = "Add validation, limitations, and next experiments for the current active finding."
        else:
            summary["key_biological_meaning"] = ""
            summary["active_finding_id"] = ""
            summary["finding_count"] = 0
            summary["discovery_stage"] = "pending"
            summary["discovery_stage_label"] = "Awaiting interpretation"
            summary["completion_label"] = "No key biological finding has been identified yet."
            summary["next_step"] = "Review completed task results at the project level."
        plan_data["finding_summary"] = summary
        if project_path:
            _write_legacy_summary_file(project_path, summary)
    if project_path:
        _write_findings_file(project_path, next_ledger)
    return next_ledger, changed


def compact_scientific_findings(ledger: dict[str, Any], *, limit: int = 12) -> dict[str, Any]:
    findings = [row for row in ledger.get("findings") or [] if isinstance(row, dict)][: max(1, limit)]
    return {
        "schema_version": ledger.get("schema_version"),
        "active_finding_id": ledger.get("active_finding_id"),
        "finding_count": ledger.get("finding_count", len(findings)),
        "findings": findings,
        "report_outline": ledger.get("report_outline") if isinstance(ledger.get("report_outline"), dict) else {},
        "question_prompts": ledger.get("question_prompts") if isinstance(ledger.get("question_prompts"), list) else [],
        "updated_at": ledger.get("updated_at"),
    }
