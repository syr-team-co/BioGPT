import json

from backend.services.biolab.project_finding_summary_service import (
    SUMMARY_REL_PATH,
    advance_finding_summary,
    generate_finding_validation_branches,
    reconcile_project_finding_summary,
    record_task_finding_summary,
)
from backend.services.biolab.project_scientific_findings_service import (
    FINDINGS_REL_PATH,
    apply_sci_navi_finding_decision,
)
from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)


def _write_artifacts(project, refs):
    for ref in refs:
        path = project / ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test artifact\n", encoding="utf-8")


def _apply_sci_navi_finding(
    project,
    *,
    action="create",
    finding_id="",
    statement,
    biological_significance="",
    source_task_ids,
    status="candidate",
    confidence="medium",
):
    plan = load_plan_json(str(project))
    ledger, changed, reason = apply_sci_navi_finding_decision(
        str(project),
        plan,
        {
            "action": action,
            "finding_id": finding_id,
            "title": statement[:80],
            "statement": statement,
            "biological_significance": biological_significance,
            "status": status,
            "confidence": confidence,
            "source_task_ids": source_task_ids,
            "evidence_summary": statement,
            "caveats": [],
            "follow_up_questions": [],
            "topic": "",
        },
    )
    assert changed is True
    assert reason == "applied"
    save_plan_json(str(project), plan)
    return ledger


def test_record_task_finding_summary_writes_project_summary(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "plan_name": "Bladder scRNA tumor distance analysis",
            "nodes": [
                {
                    "id": "qc",
                    "label": "QC",
                    "status": "success",
                    "instruction": "inspect samples",
                },
                {
                    "id": "composition",
                    "label": "Composition",
                    "status": "success",
                    "instruction": "compare TD5 TD10 TD50 distance groups",
                },
            ],
        },
    )
    _write_artifacts(project, ["outputs/composition/table.csv"])

    summary = record_task_finding_summary(
        project_path=str(project),
        task_id="composition",
        task_output="发现 TD5 距离组中免疫细胞比例升高，提示肿瘤近端存在免疫重塑。",
        execution_summary="completed",
        strategy="compare proportions",
        output_files=["outputs/composition/table.csv"],
        worker_type="bioinformatician",
    )

    assert summary is not None
    assert summary["key_biological_meaning"] == ""
    assert "No key biological finding" in summary["completion_label"]
    assert summary["last_task_update"]["task_id"] == "composition"
    assert summary["last_task_update"]["task_answer"] == "发现 TD5 距离组中免疫细胞比例升高，提示肿瘤近端存在免疫重塑"

    summary_path = project / SUMMARY_REL_PATH
    assert summary_path.exists()
    persisted = json.loads(summary_path.read_text(encoding="utf-8"))
    assert persisted["last_task_update"]["supporting_outputs"] == ["outputs/composition/table.csv"]

    plan = load_plan_json(str(project))
    assert plan["scientific_findings"]["finding_count"] == 0
    node = next(item for item in plan["nodes"] if item["id"] == "composition")
    assert node["finding_summary"]["new_key_biological_meaning"] == ""
    assert node["task_scientific_result"]["answer"] == summary["last_task_update"]["task_answer"]
    assert node["task_scientific_result"]["verdict"] == "pending_review"
    assert node["task_scientific_result"]["result_type"] == "analysis_result"
    assert node["task_scientific_result"]["finding_impact"]["finding_id"] == ""


def test_record_task_finding_summary_does_not_invent_meaning(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "plan_name": "single cell analysis",
            "nodes": [
                {"id": "qc", "label": "QC", "status": "success", "instruction": "qc"},
                {"id": "umap", "label": "UMAP", "status": "running", "instruction": "umap"},
            ],
        },
    )
    _write_artifacts(project, ["outputs/qc/report.md"])

    summary = record_task_finding_summary(
        project_path=str(project),
        task_id="qc",
        task_output="Completed container execution. Outputs: report.md.",
        execution_summary="Completed 1 ReAct turn(s). Outputs: report.md.",
        strategy="",
        output_files=["outputs/qc/report.md"],
        worker_type="bioinformatician",
    )

    assert summary is not None
    assert summary["key_biological_meaning"] == ""
    assert summary["completion_percent"] < 80
    assert "No key biological finding" in summary["completion_label"]
    plan = load_plan_json(str(project))
    result = next(item for item in plan["nodes"] if item["id"] == "qc")["task_scientific_result"]
    assert result["verdict"] == "technical_prerequisite"
    assert result["answer"] == "Technical prerequisites are complete; this task does not directly produce biological conclusions."
    assert result["completion_state"] == "complete"
    assert result["completed_work_summary"] == "Completed: results report; generated 1 artifacts."
    assert result["artifact_count"] == 1
    assert result["completed_work"][0]["label"] == "report.md"


def test_technical_task_clears_stale_legacy_meaning_without_active_finding(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "finding_summary": {
                "key_biological_meaning": "已生成简短 QC 审阅说明：outputs/qc/report.md",
                "discovery_stage": "meaning",
                "discovery_stage_label": "关键意义已形成",
                "completion_percent": 65,
            },
            "scientific_findings": {
                "schema_version": 2,
                "active_finding_id": "",
                "finding_count": 0,
                "findings": [],
            },
            "nodes": [
                {
                    "id": "bladder_initial_qc",
                    "label": "Bladder scRNA 数据盘点与 Seurat 初始 QC 概览",
                    "status": "success",
                    "scientific_question": "数据是否具备进入下游分析的基本质量和元信息条件？",
                }
            ],
        },
    )

    record_task_finding_summary(
        project_path=str(project),
        task_id="bladder_initial_qc",
        task_output="QC 与元信息盘点已完成。",
        output_files=["outputs/qc/report.md"],
    )

    plan = load_plan_json(str(project))
    assert plan["scientific_findings"]["finding_count"] == 0
    assert plan["finding_summary"]["key_biological_meaning"] == ""
    assert plan["finding_summary"]["discovery_stage"] == "pending"
    assert "No key biological finding" in plan["finding_summary"]["completion_label"]
    assert plan["nodes"][0]["task_scientific_result"]["result_type"] == "technical_prerequisite"


def test_record_task_finding_summary_uses_report_conclusion_for_technical_recovery(tmp_path):
    project = tmp_path / "project"
    report_dir = project / "outputs" / "input_recovery"
    report_dir.mkdir(parents=True)
    report_path = report_dir / "evidence_chain_recovery_report.md"
    report_path.write_text(
        "\n".join(
            [
                "# Evidence chain recovery",
                "",
                "## 一句话结论",
                "第004的 inconclusive 主要是输入定位/读取链条问题，而不是 cluster id 不一致；现已形成可重新注释的最小输入包。",
                "",
                "## 判定",
                "技术前提已恢复；无直接生物学结论。",
            ]
        ),
        encoding="utf-8",
    )
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "annotation_input_recovery",
                    "label": "注释输入恢复与一致性审查",
                    "status": "success",
                    "scientific_question": "文件定位与读取失败修复后，是否可形成最小可靠输入包？",
                }
            ]
        },
    )
    summary = record_task_finding_summary(
        project_path=str(project),
        task_id="annotation_input_recovery",
        task_output="已保留 sample L metadata 限制和 TC/TD 禁止解释说明。",
        output_files=["outputs/input_recovery/evidence_chain_recovery_report.md"],
    )

    assert summary is not None
    node = load_plan_json(str(project))["nodes"][0]
    result = node["task_scientific_result"]
    assert result["schema_version"] == 5
    assert result["verdict"] == "technical_prerequisite"
    assert result["result_type"] == "technical_prerequisite"
    assert result["answer"].startswith("第004的 inconclusive 主要是输入定位/读取链条问题")
    assert node["finding_summary"]["new_key_biological_meaning"] == ""


def test_analysis_task_is_not_technical_only_because_it_consumes_qc(tmp_path):
    project = tmp_path / "project"
    report_dir = project / "outputs" / "integrated_annotation"
    report_dir.mkdir(parents=True)
    (report_dir / "integrated_annotation_report.md").write_text(
        "\n".join(
            [
                "# 任务结果",
                "任务问题：这 5 个样本能否完成标准化、聚类与初步注释？",
                "一句话任务回答：已识别 18 个 cluster，并形成 marker 支持的初步细胞类型注释。",
            ]
        ),
        encoding="utf-8",
    )
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "integrated_clustering_annotation",
                    "label": "标准化、降维聚类与初步细胞类型注释",
                    "status": "success",
                    "objective": "基于已完成 QC 的对象执行标准化和聚类。",
                    "instruction": "读取上一轮 QC 产物并完成 marker 支持的注释。",
                }
            ]
        },
    )
    record_task_finding_summary(
        project_path=str(project),
        task_id="integrated_clustering_annotation",
        task_output="任务问题：这 5 个样本能否完成标准化、聚类与初步注释？",
        output_files=["outputs/integrated_annotation/integrated_annotation_report.md"],
    )

    result = load_plan_json(str(project))["nodes"][0]["task_scientific_result"]
    assert result["classification_revision"] == 8
    assert result["verdict"] == "pending_review"
    assert result["result_type"] == "analysis_result"
    assert result["answer"] == "已识别 18 个 cluster，并形成 marker 支持的初步细胞类型注释。"


def test_reconcile_reads_worker_structured_task_result_json(tmp_path):
    project = tmp_path / "project"
    output_dir = project / "outputs" / "integrated_annotation"
    log_dir = project / "logs" / "integrated_annotation"
    history_dir = project / ".biolab" / "sessions" / "worker_chat"
    output_dir.mkdir(parents=True)
    log_dir.mkdir(parents=True)
    history_dir.mkdir(parents=True)
    result_rel = "outputs/integrated_annotation/task_scientific_result.json"
    result_answer = (
        "四个核心条件均完成 QC、UMAP 和聚类；结果足以支持后续组成比较，"
        "但细胞类型注释仍为描述性初步注释。"
    )
    (project / result_rel).write_text(
        json.dumps(
            {
                "task_id": "integrated_annotation",
                "one_sentence_answer": result_answer,
                "evidence_claims": [
                    "QC 后共保留 43,417 个细胞并形成 19 个 cluster。",
                    "11/19 个 cluster 获得 marker 支持的初步注释。",
                ],
                "limitations": [
                    "8 个 cluster 保留 unknown/uncertain，不能强行解释。"
                ],
                "key_artifacts": [
                    "outputs/integrated_annotation/umap_by_cluster.png"
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (log_dir / "latest_result.json").write_text(
        json.dumps(
            {
                "status": "success",
                "output_files": [
                    result_rel,
                    "outputs/integrated_annotation/umap_by_cluster.png",
                ],
            }
        ),
        encoding="utf-8",
    )
    (history_dir / "roster_worker.jsonl").write_text(
        json.dumps(
            {
                "role": "worker",
                "content": (
                    "Task: integrated_annotation\n"
                    "一句话任务回答：四个核心条件均完成 QC、UMAP 和聚类。"
                ),
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "integrated_annotation",
                    "label": "Seurat 整合、聚类与初步注释",
                    "status": "success",
                    "scientific_question": "能否形成可解释的整合细胞图谱？",
                    "finding_summary": {"task_id": "integrated_annotation"},
                    "task_scientific_result": {
                        "schema_version": 5,
                        "classification_revision": 7,
                        "answer": "任务已完成，具体项目意义等待 Sci-Navi 审阅。",
                    },
                }
            ]
        },
    )

    plan, changed = reconcile_project_finding_summary(str(project))

    assert changed is True
    result = plan["nodes"][0]["task_scientific_result"]
    assert result["classification_revision"] == 8
    assert result["direct_answer"] == result_answer
    assert result["task_aim_status"] == "met"
    assert [claim["statement"] for claim in result["evidence_claims"]] == [
        "QC 后共保留 43,417 个细胞并形成 19 个 cluster。",
        "11/19 个 cluster 获得 marker 支持的初步注释。",
    ]
    assert result["evidence_claims"][0]["source_artifact"] == result_rel
    assert "8 个 cluster 保留 unknown/uncertain" in result["limitations"][0]
    assert result_rel in result["relevant_artifacts"]
    assert "outputs/integrated_annotation/umap_by_cluster.png" in result["relevant_artifacts"]


def test_reconcile_reclassifies_legacy_qc_referencing_analysis_result(tmp_path):
    project = tmp_path / "project"
    report_dir = project / "outputs" / "integrated_annotation"
    log_dir = project / "logs" / "integrated_clustering_annotation"
    report_dir.mkdir(parents=True)
    log_dir.mkdir(parents=True)
    report_rel_path = "outputs/integrated_annotation/integrated_annotation_report.md"
    (project / report_rel_path).write_text(
        "任务问题：是否完成聚类？\n一句话任务回答：完成 18 个 cluster 的初步注释。",
        encoding="utf-8",
    )
    (log_dir / "latest_result.json").write_text(
        json.dumps({"status": "success", "output_files": [report_rel_path]}),
        encoding="utf-8",
    )
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "integrated_clustering_annotation",
                    "label": "标准化、聚类与初步注释",
                    "status": "success",
                    "objective": "基于已完成 QC 的对象继续分析。",
                    "finding_summary": {"task_id": "integrated_clustering_annotation"},
                    "task_scientific_result": {
                        "schema_version": 4,
                        "result_type": "technical_prerequisite",
                        "verdict": "technical_prerequisite",
                        "answer": "技术前置已完成。",
                    },
                }
            ],
        },
    )

    plan, changed = reconcile_project_finding_summary(str(project))

    assert changed is True
    result = plan["nodes"][0]["task_scientific_result"]
    assert result["classification_revision"] == 8
    assert result["result_type"] == "analysis_result"
    assert result["verdict"] == "pending_review"
    assert result["answer"] == "完成 18 个 cluster 的初步注释。"


def test_reconcile_recovers_answer_from_legacy_worker_chat_history(tmp_path):
    project = tmp_path / "project"
    log_dir = project / "logs" / "integrated_clustering_annotation"
    history_dir = project / ".biolab" / "sessions" / "worker_chat"
    log_dir.mkdir(parents=True)
    history_dir.mkdir(parents=True)
    (log_dir / "latest_result.json").write_text(
        json.dumps({"status": "success", "output_files": ["outputs/clusters.csv"]}),
        encoding="utf-8",
    )
    (history_dir / "roster_worker.jsonl").write_text(
        json.dumps(
            {
                "role": "worker",
                "content": (
                    "Task completed successfully.\n"
                    "Task: 基于上一轮 QC 结果完成分析。\n"
                    "任务问题：是否完成聚类与注释？\n"
                    "一句话任务回答：已识别 18 个 cluster，并完成 marker 支持的初步注释。"
                ),
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "integrated_clustering_annotation",
                    "label": "标准化、聚类与初步注释",
                    "status": "success",
                    "objective": "基于上一轮 QC 结果完成分析。",
                    "instruction": "基于上一轮 QC 结果完成分析。",
                    "finding_summary": {"task_id": "integrated_clustering_annotation"},
                    "task_scientific_result": {
                        "schema_version": 4,
                        "classification_revision": 2,
                        "result_type": "analysis_result",
                        "verdict": "pending_review",
                        "answer": "任务已完成，具体项目意义等待 Sci-Navi 审阅。",
                    },
                }
            ],
        },
    )

    plan, changed = reconcile_project_finding_summary(str(project))

    assert changed is True
    result = plan["nodes"][0]["task_scientific_result"]
    assert result["classification_revision"] == 8
    assert result["answer"] == "已识别 18 个 cluster，并完成 marker 支持的初步注释"


def test_record_task_finding_summary_marks_turn_limit_as_partial_and_lists_real_outputs(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "plan_name": "single cell annotation",
            "nodes": [
                {
                    "id": "annotation_review",
                    "label": "Cluster annotation review",
                    "status": "success",
                    "scientific_question": "主要 cluster 对应哪些细胞类型？",
                }
            ],
        },
    )
    _write_artifacts(
        project,
        [
            "outputs/annotation/input_recovery_diagnostic.csv",
            "outputs/annotation/canonical_marker_cluster_dotplot.png",
            "outputs/annotation/concise_annotation_evidence_matrix.csv",
        ],
    )

    summary = record_task_finding_summary(
        project_path=str(project),
        task_id="annotation_review",
        task_output=(
            "Execution reached the kernel turn limit after the last incremental step completed successfully. "
            "Review the outputs to confirm the final scientific interpretation."
        ),
        execution_summary="Completed 60 ReAct turn(s).",
        output_files=[
            "outputs/annotation/input_recovery_diagnostic.csv",
            "outputs/annotation/canonical_marker_cluster_dotplot.png",
            "outputs/annotation/concise_annotation_evidence_matrix.csv",
        ],
    )

    assert summary is not None
    result = load_plan_json(str(project))["nodes"][0]["task_scientific_result"]
    assert result["schema_version"] == 5
    assert result["classification_revision"] == 8
    assert result["completion_state"] == "partial"
    assert result["completion_label"] == "Partially complete"
    assert result["answer"] == "No final scientific conclusion has been reached."
    assert "marker expression plots" in result["completed_work_summary"]
    assert "annotation evidence summary" in result["completed_work_summary"]
    assert result["artifact_count"] == 3
    assert "reached the turn limit" in result["remaining_work_summary"]
    assert result["completed_work"][0]["label"] == "canonical_marker_cluster_dotplot.png"
    assert "final results" in result["next_action"]


def test_record_task_finding_summary_accumulates_distinct_scientific_findings(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "plan_name": "Bladder scRNA tumor distance analysis",
            "nodes": [
                {"id": "annotation", "label": "Cell type annotation", "status": "success"},
                {"id": "composition", "label": "Distance composition", "status": "success"},
            ],
        },
    )
    _write_artifacts(
        project,
        [
            "outputs/annotation/celltype_annotation_table.tsv",
            "outputs/composition/celltype_proportions.csv",
        ],
    )

    record_task_finding_summary(
        project_path=str(project),
        task_id="annotation",
        task_output="发现主要 cluster 可稳定注释为尿路上皮、T/NK 和髓系细胞群。",
        output_files=["outputs/annotation/celltype_annotation_table.tsv"],
        worker_type="scRNAseqSeurat",
    )
    _apply_sci_navi_finding(
        project,
        finding_id="finding_annotation",
        statement="发现主要 cluster 可稳定注释为尿路上皮、T/NK 和髓系细胞群。",
        source_task_ids=["annotation"],
    )
    record_task_finding_summary(
        project_path=str(project),
        task_id="composition",
        task_output="发现 TD5 距离组中免疫细胞比例升高，提示肿瘤近端存在免疫重塑。",
        output_files=["outputs/composition/celltype_proportions.csv"],
        worker_type="scRNAseqSeurat",
    )
    _apply_sci_navi_finding(
        project,
        finding_id="finding_composition",
        statement="发现 TD5 距离组中免疫细胞比例升高，提示肿瘤近端存在免疫重塑。",
        biological_significance="肿瘤近端可能存在免疫重塑。",
        source_task_ids=["composition"],
    )

    plan = load_plan_json(str(project))
    ledger = plan["scientific_findings"]
    summary = plan["finding_summary"]
    assert summary["schema_version"] == 3
    assert summary["finding_count"] == 2
    assert ledger["schema_version"] == 2
    assert ledger["finding_count"] == 2
    assert ledger["active_finding_id"] == "finding_composition"
    assert {item["id"] for item in ledger["findings"]} == {
        "finding_annotation",
        "finding_composition",
    }
    composition = next(item for item in ledger["findings"] if item["id"] == "finding_composition")
    assert composition["topic"] == "composition"
    assert composition["biological_significance"] == summary["key_biological_meaning"]
    assert composition["evidence"][0]["supporting_outputs"] == ["outputs/composition/celltype_proportions.csv"]
    assert any(
        "finding_composition" in section["finding_ids"]
        for section in ledger["report_outline"]["sections"]
    )
    persisted = json.loads((project / FINDINGS_REL_PATH).read_text(encoding="utf-8"))
    assert persisted["finding_count"] == 2


def test_record_task_finding_summary_updates_existing_finding_without_duplicate(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {"nodes": [{"id": "annotation", "label": "Annotation", "status": "success"}]},
    )

    first = "发现主要 cluster 可注释为免疫和上皮细胞群。"
    second = "发现主要 cluster 可稳定注释为 B、T/NK、髓系和尿路上皮细胞群。"
    record_task_finding_summary(
        project_path=str(project),
        task_id="annotation",
        task_output=first,
        output_files=["outputs/annotation/celltype_annotation_table.tsv"],
    )
    _apply_sci_navi_finding(
        project,
        finding_id="finding_annotation",
        statement=first,
        source_task_ids=["annotation"],
    )
    record_task_finding_summary(
        project_path=str(project),
        task_id="annotation",
        task_output=second,
        output_files=["outputs/annotation/celltype_annotation_table.tsv"],
    )
    _apply_sci_navi_finding(
        project,
        action="update",
        finding_id="finding_annotation",
        statement=second,
        source_task_ids=["annotation"],
    )

    ledger = load_plan_json(str(project))["scientific_findings"]
    assert ledger["finding_count"] == 1
    assert ledger["findings"][0]["id"] == "finding_annotation"
    assert "B、T/NK" in ledger["findings"][0]["statement"]


def test_validation_task_adds_evidence_to_active_finding(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "nodes": [
                {"id": "composition", "label": "Composition finding", "status": "success"},
                {"id": "sample_level_validation", "label": "Sample-level Validation", "status": "success"},
            ]
        },
    )
    initial = "发现 TD5 距离组中免疫细胞比例升高，提示肿瘤近端存在免疫重塑。"
    record_task_finding_summary(
        project_path=str(project),
        task_id="composition",
        task_output=initial,
        output_files=["outputs/composition/celltype_proportions.csv"],
    )
    _apply_sci_navi_finding(
        project,
        finding_id="finding_composition",
        statement=initial,
        source_task_ids=["composition"],
    )
    record_task_finding_summary(
        project_path=str(project),
        task_id="sample_level_validation",
        task_output="样本级复核结果支持该差异方向一致且稳健。",
        output_files=["outputs/sample_level_validation/sample_level_effects.csv"],
    )
    _apply_sci_navi_finding(
        project,
        action="update",
        finding_id="finding_composition",
        statement=initial,
        source_task_ids=["composition", "sample_level_validation"],
        status="supported",
        confidence="high",
    )

    plan = load_plan_json(str(project))
    summary = plan["finding_summary"]
    ledger = plan["scientific_findings"]
    assert ledger["finding_count"] == 1
    finding = ledger["findings"][0]
    assert finding["id"] == "finding_composition"
    assert finding["statement"] == initial
    assert finding["status"] == "supported"
    assert finding["confidence"] == "high"
    assert len(finding["evidence"]) == 2
    assert finding["evidence"][-1]["relation"] == "supports"
    assert summary["key_biological_meaning"] == initial
    result = next(item for item in plan["nodes"] if item["id"] == "sample_level_validation")["task_scientific_result"]
    assert result["verdict"] == "pending_review"
    assert result["finding_impact"]["relation"] == "none"


def test_record_task_finding_summary_reads_de_outputs_for_concrete_finding(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    out_dir = project / "outputs" / "celltype_specific_DE_epithelial"
    out_dir.mkdir(parents=True)
    summary_md = out_dir / "epithelial_DE_summary.md"
    summary_md.write_text(
        """# Epithelial / Tumor-related Cell Differential Expression Summary

## Differential expression result overview

| Comparison | TC cells | Reference cells | Tested genes | Significant genes (adj.P < 0.05) | TC-up significant | TC-down significant | Result table |
|---|---:|---:|---:|---:|---:|---:|---|
| TC_vs_L | 2061 | 248 | 9751 | 3802 | 1450 | 2352 | `outputs/celltype_specific_DE_epithelial/epithelial_TC_vs_L_markers.csv` |
| TC_vs_TD5mm | 2061 | 813 | 7772 | 3767 | 2819 | 948 | `outputs/celltype_specific_DE_epithelial/epithelial_TC_vs_TD5mm_markers.csv` |

## Top significant genes by comparison

### TC vs L

- Top TC-up genes: SPINK1 (log2FC=10.238, adj.P=2.25e-116); FABP4 (log2FC=6.726, adj.P=2.53e-103); KRT17 (log2FC=2.535, adj.P=8.06e-68)
- Top TC-down / reference-up genes: DLEU7 (log2FC=-6.322, adj.P=1.22e-196); SYT1 (log2FC=-4.656, adj.P=2.39e-189)

### TC vs TD5mm

- Top TC-up genes: MUC1 (log2FC=2.002, adj.P=1.06e-117); S100A11 (log2FC=1.256, adj.P=2.49e-109)
- Top TC-down / reference-up genes: IGKC (log2FC=-3.062, adj.P=1.20e-256); IGHA1 (log2FC=-2.952, adj.P=6.06e-234)
""",
        encoding="utf-8",
    )
    save_plan_json(
        str(project),
        {
            "plan_name": "Bladder scRNA tumor distance analysis",
            "nodes": [
                {
                    "id": "epithelial_de",
                    "label": "Epithelial DE",
                    "status": "success",
                    "instruction": "compare TC vs L TD5 TD10 TD50 epithelial differential expression",
                }
            ],
        },
    )

    summary = record_task_finding_summary(
        project_path=str(project),
        task_id="epithelial_de",
        task_output="任务已完成：基于已注释的 Seurat 对象筛选上皮/肿瘤相关细胞后，完成了差异表达分析。",
        execution_summary="Completed 60 ReAct turn(s). Outputs: epithelial_DE_summary.md.",
        strategy="",
        output_files=["outputs/celltype_specific_DE_epithelial/epithelial_DE_summary.md"],
        worker_type="scRNAseqSeurat",
    )

    assert summary is not None
    assert summary["key_biological_meaning"] == ""
    task_answer = load_plan_json(str(project))["nodes"][0]["task_scientific_result"]["answer"]
    assert "extensive differential expression" in task_answer
    assert "3802" in task_answer
    assert "3767" in task_answer
    assert "SPINK1" in task_answer
    assert "MUC1" in task_answer
    assert "IGKC" in task_answer
    assert "4269 genes are upregulated in TC" in task_answer
    assert "3300 in reference/adjacent groups" in task_answer
    assert not task_answer.startswith("任务已完成")


def test_record_task_finding_summary_reads_annotation_table_and_ignores_blocked_text(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    out_dir = project / "outputs" / "annotation"
    out_dir.mkdir(parents=True)
    (out_dir / "celltype_annotation_table.tsv").write_text(
        "\t".join(["cluster", "annotation", "key_markers", "confidence", "remarks"])
        + "\n"
        + "\n".join(
            [
                "0\tB cell\tMS4A1,PAX5\thigh\tB-cell markers",
                "1\tUrothelial epithelial cell\tKRT7,KRT19\thigh\tEpithelial markers",
                "2\tMacrophage/monocyte\tC1QA,LYZ\tmedium\tMyeloid markers",
                "3\tFibroblast/stromal cell\tDCN,LUM\tlow\tStromal markers",
            ]
        ),
        encoding="utf-8",
    )
    save_plan_json(
        str(project),
        {
            "plan_name": "Bladder scRNA tumor distance analysis",
            "nodes": [
                {
                    "id": "annotation",
                    "label": "Annotation",
                    "status": "success",
                    "instruction": "annotate clusters",
                }
            ],
        },
    )

    summary = record_task_finding_summary(
        project_path=str(project),
        task_id="annotation",
        task_output="项目文件扫描未发现可直接使用的稳定细胞类型注释结果表",
        execution_summary="",
        strategy="",
        output_files=["outputs/annotation/celltype_annotation_table.tsv"],
        worker_type="scRNAseqSeurat",
    )

    assert summary is not None
    assert summary["key_biological_meaning"] == ""
    task_answer = load_plan_json(str(project))["nodes"][0]["task_scientific_result"]["answer"]
    assert "未发现可直接使用" not in task_answer
    assert "4 clusters" in task_answer
    assert "Urothelial" in task_answer
    assert "Myeloid" in task_answer
    assert "annotation basis" in task_answer


def test_reconcile_project_finding_summary_backfills_success_node_from_latest_result(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "logs" / "annotation").mkdir(parents=True)
    out_dir = project / "outputs" / "annotation"
    out_dir.mkdir(parents=True)
    (out_dir / "celltype_annotation_table.tsv").write_text(
        "cluster\tannotation\tkey_markers\tconfidence\tremarks\n"
        "0\tB cell\tMS4A1\thigh\tB-cell markers\n"
        "1\tUrothelial epithelial cell\tKRT19\thigh\tEpithelial markers\n",
        encoding="utf-8",
    )
    (project / "logs" / "annotation" / "latest_result.json").write_text(
        json.dumps(
            {
                "status": "success",
                "output_files": ["outputs/annotation/celltype_annotation_table.tsv"],
            }
        ),
        encoding="utf-8",
    )
    save_plan_json(
        str(project),
        {
            "plan_name": "Bladder scRNA tumor distance analysis",
            "finding_summary": {
                "key_biological_meaning": "项目文件扫描未发现可直接使用的稳定细胞类型注释结果表",
                "completion_percent": 65,
            },
            "nodes": [
                {
                    "id": "annotation",
                    "label": "Annotation",
                    "status": "success",
                    "worker_type": "scRNAseqSeurat",
                }
            ],
        },
    )

    plan, changed = reconcile_project_finding_summary(str(project))

    assert changed is True
    assert plan is not None
    summary = plan["finding_summary"]
    assert summary["key_biological_meaning"] == ""
    assert plan["nodes"][0]["finding_summary"]["new_key_biological_meaning"] == ""
    task_answer = plan["nodes"][0]["task_scientific_result"]["answer"]
    assert "2 clusters" in task_answer
    assert "Urothelial" in task_answer


def test_reconcile_preserves_existing_task_meaning_when_historical_log_has_no_text(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    existing_meaning = "发现 TC 侧上皮细胞应激相关程序升高，提示肿瘤核心状态重塑"
    save_plan_json(
        str(project),
        {
            "finding_summary": {
                "current_objective": "Keep this project objective unchanged.",
                "key_biological_meaning": f"{existing_meaning}，并已形成项目级候选发现。",
            },
            "scientific_findings": {
                "active_finding_id": "finding_existing",
                "finding_count": 1,
                "findings": [
                    {
                        "id": "finding_existing",
                        "statement": f"{existing_meaning}，并已形成项目级候选发现。",
                        "source_task_ids": ["historical_task"],
                    }
                ],
            },
            "nodes": [
                {
                    "id": "historical_task",
                    "label": "Historical analysis",
                    "status": "success",
                    "finding_summary": {
                        "task_id": "historical_task",
                        "new_key_biological_meaning": existing_meaning,
                    },
                }
            ]
        },
    )

    plan, changed = reconcile_project_finding_summary(str(project))

    assert changed is True
    assert plan["nodes"][0]["task_scientific_result"]["answer"] == existing_meaning
    assert plan["nodes"][0]["task_scientific_result"]["verdict"] == "pending_review"
    assert plan["nodes"][0]["task_scientific_result"]["finding_impact"]["finding_id"] == ""
    assert plan["scientific_findings"]["finding_count"] == 1
    assert plan["finding_summary"]["current_objective"] == "Keep this project objective unchanged."


def test_reconcile_marks_generic_historical_completion_as_technical_prerequisite(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "finding_summary": {"current_objective": "Preserve objective."},
            "nodes": [
                {
                    "id": "qc_task",
                    "label": "QC",
                    "status": "success",
                    "finding_summary": {
                        "task_id": "qc_task",
                        "new_key_biological_meaning": "已完成基础 QC 分析并生成摘要、图表和对象路径说明",
                    },
                }
            ],
        },
    )

    plan, changed = reconcile_project_finding_summary(str(project))

    assert changed is True
    result = plan["nodes"][0]["task_scientific_result"]
    assert result["schema_version"] == 5
    assert result["verdict"] == "technical_prerequisite"
    assert result["answer"] == "Technical prerequisites are complete; this task does not directly produce biological conclusions."
    assert plan["finding_summary"]["current_objective"] == "Preserve objective."


def test_task_result_preserves_direct_answer_and_builds_quantitative_evidence_digest(
    tmp_path,
):
    project = tmp_path / "project"
    output_dir = project / "outputs" / "composition"
    output_dir.mkdir(parents=True)
    summary_rel = "outputs/composition/region_celltype_composition_task_summary.md"
    evidence_rel = "outputs/composition/region_candidate_evidence.csv"
    confounding_rel = "outputs/composition/confounding_sensitivity_summary.txt"
    (project / summary_rel).write_text(
        "# 任务总结\n\n"
        "## 一句话回答\n"
        "总结文件中的回答不应覆盖 Worker 的显式任务回答。\n",
        encoding="utf-8",
    )
    (project / evidence_rel).write_text(
        "evidence_rank,level,cell_group,comparison,region_1,region_2,"
        "proportion_region_1,proportion_region_2,"
        "effect_proportion_difference_region1_minus_region2,"
        "p_adj_BH_all_tests,direction\n"
        "1,major_cell_type,B cells,TC vs L,TC,L,0.027,0.464,-0.437,"
        "0.001,L enriched\n"
        "2,major_cell_type,epithelial candidate,TD10mm vs L,TD10mm,L,"
        "0.345,0.021,0.324,0.004,TD10mm enriched\n",
        encoding="utf-8",
    )
    (project / confounding_rel).write_text(
        "region 与 sample_id/batch 基本共线，缺少独立生物学重复；"
        "排除低置信度 cluster 后 major cell type 最大比例变化为 0.459。",
        encoding="utf-8",
    )
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "composition",
                    "label": "五区域细胞组成比较",
                    "status": "success",
                    "scientific_question": "五区域细胞组成是否存在稳健差异？",
                }
            ]
        },
    )

    record_task_finding_summary(
        project_path=str(project),
        task_id="composition",
        task_output=(
            "任务问题：五区域细胞组成是否存在稳健差异？\n"
            "一句话任务回答：五区域存在幅度较大的数据集内组成差异候选，"
            "但当前不能排除样本来源、批次和注释不确定性的解释。\n"
            "Approach：读取统计表并完成敏感性检查。"
        ),
        execution_summary="completed",
        output_files=[summary_rel, evidence_rel, confounding_rel],
        worker_type="scRNAseqSeurat",
    )

    result = load_plan_json(str(project))["nodes"][0]["task_scientific_result"]
    assert result["schema_version"] == 5
    assert result["task_aim_status"] == "met"
    assert result["direct_answer"].startswith("五区域存在幅度较大的数据集内组成差异候选")
    assert "任务问题" not in result["direct_answer"]
    assert result["finding_eligibility"] == "candidate"
    assert result["evidence_claims"][0]["statement"].startswith(
        "B cells (major_cell_type); TC 2.7% vs L 46.4%"
    )
    assert result["evidence_claims"][0]["source_artifact"] == evidence_rel
    assert any("region 与 sample_id/batch 基本共线" in item for item in result["limitations"])
    assert {summary_rel, evidence_rel, confounding_rel}.issubset(
        set(result["relevant_artifacts"])
    )


def test_advance_finding_summary_progresses_science_stage_without_nodes(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "plan_name": "Bladder scRNA tumor distance analysis",
            "nodes": [
                {
                    "id": "epithelial_de",
                    "label": "Epithelial DE",
                    "status": "success",
                    "instruction": "compare epithelial differential expression",
                }
            ],
        },
    )
    summary = record_task_finding_summary(
        project_path=str(project),
        task_id="epithelial_de",
        task_output=(
            "发现 TC 侧突出上调 SPINK1/MUC1/KRT17，"
            "参考/邻近侧突出 IGKC/IGHA1/JCHAIN，提示肿瘤核心上皮状态重塑。"
        ),
        execution_summary="",
        strategy="",
        output_files=["outputs/epithelial_de/report.md"],
        worker_type="scRNAseqSeurat",
    )
    assert summary is not None
    _apply_sci_navi_finding(
        project,
        finding_id="finding_epithelial_de",
        statement=(
            "发现 TC 侧突出上调 SPINK1/MUC1/KRT17，"
            "参考/邻近侧突出 IGKC/IGHA1/JCHAIN，提示肿瘤核心上皮状态重塑。"
        ),
        source_task_ids=["epithelial_de"],
    )
    summary = load_plan_json(str(project))["finding_summary"]
    assert summary["discovery_stage"] == "meaning"

    advanced = advance_finding_summary(str(project))

    assert advanced is not None
    assert advanced["discovery_stage"] == "validation"
    assert advanced["discovery_stage_label"] == "Validation plan"
    assert advanced["completion_percent"] == 75
    assert "validation planning" in advanced["completion_label"]
    assert advanced["current_objective"] == "Validate the robustness of the current finding and check whether sample bias, unequal cell counts, or contamination drive it."
    assert advanced["objective_history"][-1]["objective"] == summary["current_objective"]
    assert advanced["objective_history"][-1]["discovery_stage"] == "meaning"
    assert "SPINK1/MUC1/KRT17" in advanced["next_step"]
    assert "不创建" not in advanced["next_step"]

    plan = load_plan_json(str(project))
    assert len(plan["nodes"]) == 1
    assert plan["finding_summary"]["discovery_stage"] == "validation"

    advanced_again = advance_finding_summary(str(project))
    assert advanced_again is not None
    assert advanced_again["discovery_stage"] == "limitations"
    assert advanced_again["completion_percent"] == 88
    assert advanced_again["objective_history"][-1]["discovery_stage"] == "validation"
    assert "limitations" in advanced_again["next_step"]


def test_generate_finding_validation_branches_rolls_one_formal_card_at_a_time(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "plan_name": "Bladder scRNA tumor distance analysis",
            "nodes": [
                {
                    "id": "celltype_specific_DE_epithelial",
                    "label": "Epithelial DE",
                    "status": "success",
                    "instruction": "compare epithelial differential expression",
                }
            ],
        },
    )
    summary = record_task_finding_summary(
        project_path=str(project),
        task_id="celltype_specific_DE_epithelial",
        task_output=(
            "发现 TC 侧突出上调 SPINK1/MUC1/KRT17，"
            "参考/邻近侧突出 IGKC/IGHA1/JCHAIN，提示肿瘤核心上皮状态重塑。"
        ),
        execution_summary="",
        strategy="",
        output_files=["outputs/epithelial_de/report.md"],
        worker_type="scRNAseqSeurat",
    )
    assert summary is not None
    _apply_sci_navi_finding(
        project,
        finding_id="finding_celltype_specific_DE_epithelial",
        statement=(
            "发现 TC 侧突出上调 SPINK1/MUC1/KRT17，"
            "参考/邻近侧突出 IGKC/IGHA1/JCHAIN，提示肿瘤核心上皮状态重塑。"
        ),
        source_task_ids=["celltype_specific_DE_epithelial"],
    )

    plan, added = generate_finding_validation_branches(str(project))

    assert plan is not None
    assert added == 1
    node_map = {node["id"]: node for node in plan["nodes"]}
    assert "sample_level_validation" in node_map
    assert "pathway_signature_validation" not in node_map
    current = node_map["sample_level_validation"]
    assert current["status"] == "proposed"
    assert current["dependencies"] == ["celltype_specific_DE_epithelial"]
    assert current["node_type"] == "planner_generated_validation_task"
    assert current["planner_mode"]["role"] == "science_task_planner"
    assert current["planner_mode"]["can_execute"] is False
    assert current["execution_mode"]["preflight_required"] is True
    assert plan["finding_summary"]["validation_branch_plan"]["source_node_id"] == "celltype_specific_DE_epithelial"
    assert plan["finding_summary"]["validation_branch_plan"]["planner_mode"] == "science_task_planner"
    assert plan["finding_summary"]["validation_branch_plan"]["user_confirmation_required"] is True
    roadmap = plan["finding_summary"]["validation_branch_plan"]["roadmap"]
    assert [item["candidate_id"] for item in roadmap] == [
        "sample_level_validation",
        "pathway_signature_validation",
        "contamination_ambient_check",
        "finding_synthesis",
    ]
    assert [item["state"] for item in roadmap] == ["current", "upcoming", "upcoming", "upcoming"]
    assert "Only task card sample_level_validation" in plan["finding_summary"]["next_step"]

    plan_again, added_again = generate_finding_validation_branches(str(project))
    assert plan_again is not None
    assert added_again == 0
    assert len(plan_again["nodes"]) == len(plan["nodes"])

    plan_again["nodes"][-1]["status"] = "success"
    plan_again["nodes"][-1]["task_scientific_result"] = {
        "verdict": "supports",
        "verdict_label": "支持当前发现",
        "answer": "样本层面方向一致。",
        "next_action": "继续检查通路意义。",
    }
    save_plan_json(str(project), plan_again)

    advanced, advanced_count = generate_finding_validation_branches(str(project))

    assert advanced is not None
    assert advanced_count == 1
    advanced_map = {node["id"]: node for node in advanced["nodes"]}
    next_node = advanced_map["pathway_signature_validation"]
    assert next_node["dependencies"] == [
        "celltype_specific_DE_epithelial",
        "sample_level_validation",
    ]
    assert next_node["planning_basis"]["based_on_task_ids"] == ["sample_level_validation"]
    assert "样本层面方向一致" in next_node["rationale"]
