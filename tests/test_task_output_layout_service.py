from __future__ import annotations

import json

from backend.services.biolab.task_output_layout_service import (
    allocate_task_output_layout,
    finalize_task_report,
    normalize_expected_outputs,
    prepare_task_output_layout,
    publish_task_output_attempt,
    runtime_task_action,
    sanitize_task_title,
    task_staging_output_dir,
    trash_task_outputs,
    update_task_output_manifest,
)
from backend.services.biolab.workspace.workspace_bundle_service import save_plan_json


def test_allocates_monotonic_readable_task_output_directories(tmp_path):
    first = allocate_task_output_layout(
        str(tmp_path),
        title="检查输入数据 / 元数据结构",
    )
    second = allocate_task_output_layout(
        str(tmp_path),
        title="构建 Seurat 对象",
    )

    assert first["task_no"] == "T001"
    assert first["output_dir"] == "outputs/T001_检查输入数据_元数据结构"
    assert second["task_no"] == "T002"
    assert second["output_dir"] == "outputs/T002_构建_Seurat_对象"


def test_reuses_matching_unstarted_task_card_number(tmp_path):
    save_plan_json(
        str(tmp_path),
        {
            "nodes": [
                {
                    "id": "planned-inventory",
                    "task_no": "T007",
                    "title": "检查输入数据",
                    "status": "proposed",
                }
            ]
        },
    )

    layout = allocate_task_output_layout(
        str(tmp_path),
        title="检查输入数据",
    )

    assert layout["task_no"] == "T007"
    assert layout["output_dir"] == "outputs/T007_检查输入数据"


def test_sanitizes_task_title_without_losing_readable_unicode():
    assert sanitize_task_title('  QC: 肿瘤/淋巴?  "结果"  ') == "QC_肿瘤_淋巴_结果"


def test_normalizes_declared_outputs_under_readable_task_bundle():
    outputs = normalize_expected_outputs(
        [
            "tables/sample_inventory.csv",
            "plots/qc.png",
            "report.md",
            "outputs/<action_id>/legacy.tsv",
            "A concise direct answer",
        ],
        action_id="act_12345678",
        output_dir="outputs/T003_输入核查",
    )

    assert outputs == [
        "outputs/T003_输入核查/tables/sample_inventory.csv",
        "outputs/T003_输入核查/plots/qc.png",
        "outputs/T003_输入核查/report.md",
        "outputs/T003_输入核查/legacy.tsv",
        "A concise direct answer",
    ]


def test_prepares_standard_directories_and_updates_manifest(tmp_path):
    action = {
        "action_id": "act_12345678",
        "task_no": "T001",
        "title": "输入数据核查",
        "output_layout_version": 1,
        "output_dir": "outputs/T001_输入数据核查",
    }

    prepared = prepare_task_output_layout(str(tmp_path), action=action)
    output_root = tmp_path / "outputs" / "T001_输入数据核查"

    assert prepared["status"] == "prepared"
    for dirname in ("plots", "tables", "scripts", "objects"):
        assert (output_root / dirname).is_dir()
    assert (output_root / "report.md").is_file()

    artifact = output_root / "tables" / "inventory.csv"
    artifact.write_text("sample_id\nTC\n", encoding="utf-8")
    updated = update_task_output_manifest(
        str(tmp_path),
        action=action,
        status="completed",
        artifacts=["outputs/T001_输入数据核查/tables/inventory.csv"],
    )
    persisted = json.loads((output_root / "manifest.json").read_text(encoding="utf-8"))

    assert updated["status"] == "completed"
    assert persisted["action_id"] == "act_12345678"
    assert persisted["task_no"] == "T001"
    assert persisted["artifacts"] == [
        "outputs/T001_输入数据核查/tables/inventory.csv"
    ]

    report_path = finalize_task_report(
        str(tmp_path),
        action=action,
        status="completed",
        summary="共发现 5 个完整的 10x 样本。",
    )
    assert report_path == "outputs/T001_输入数据核查/report.md"
    assert "共发现 5 个完整的 10x 样本" in (output_root / "report.md").read_text(
        encoding="utf-8"
    )


def test_replacement_publishes_staging_and_archives_previous_official_result(tmp_path):
    old_root = tmp_path / "outputs" / "T004_Default_parameters"
    old_root.mkdir(parents=True)
    (old_root / "old.txt").write_text("old", encoding="utf-8")
    action = {
        "action_id": "act_replacement01",
        "task_no": "T004",
        "title": "PC30 parameters",
        "output_layout_version": 1,
        "output_dir": "outputs/T004_PC30_parameters",
        "runtime_output_dir": task_staging_output_dir("act_replacement01"),
    }
    runtime_action = runtime_task_action(action)
    prepare_task_output_layout(str(tmp_path), action=runtime_action)
    staging_root = tmp_path / action["runtime_output_dir"]
    (staging_root / "tables" / "result.csv").write_text("pc\n30\n", encoding="utf-8")

    result = publish_task_output_attempt(str(tmp_path), action=action)

    official_root = tmp_path / "outputs" / "T004_PC30_parameters"
    assert result["published"] is True
    assert (official_root / "tables" / "result.csv").read_text(encoding="utf-8") == "pc\n30\n"
    assert not old_root.exists()
    archived = tmp_path / result["archived_output_dirs"][0]
    assert (archived / "old.txt").read_text(encoding="utf-8") == "old"


def test_failed_replacement_staging_does_not_touch_official_result(tmp_path):
    old_root = tmp_path / "outputs" / "T004_Default_parameters"
    old_root.mkdir(parents=True)
    (old_root / "old.txt").write_text("old", encoding="utf-8")
    action = {
        "action_id": "act_replacement02",
        "task_no": "T004",
        "title": "PC30 parameters",
        "output_layout_version": 1,
        "output_dir": "outputs/T004_PC30_parameters",
        "runtime_output_dir": task_staging_output_dir("act_replacement02"),
    }

    prepare_task_output_layout(str(tmp_path), action=runtime_task_action(action))

    assert (old_root / "old.txt").read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "outputs" / "T004_PC30_parameters").exists()


def test_task_delete_moves_official_folder_to_recoverable_trash(tmp_path):
    official_root = tmp_path / "outputs" / "T004_Default_parameters"
    official_root.mkdir(parents=True)
    (official_root / "result.csv").write_text("value\n1\n", encoding="utf-8")

    moved = trash_task_outputs(
        str(tmp_path),
        task_no="T004",
        action_id="act_delete01",
    )

    assert not official_root.exists()
    assert len(moved) == 1
    trashed = tmp_path / moved[0]
    assert (trashed / "result.csv").read_text(encoding="utf-8") == "value\n1\n"
