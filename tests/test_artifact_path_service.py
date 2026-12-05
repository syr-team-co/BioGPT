from backend.services.biolab.artifact_path_service import (
    existing_project_file_refs,
    normalize_project_file_ref,
)


def test_normalize_project_file_ref_requires_real_contained_file(tmp_path):
    project = tmp_path / "project"
    output = project / "outputs" / "T001"
    output.mkdir(parents=True)
    report = output / "report.csv"
    report.write_text("x\n1\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")

    assert normalize_project_file_ref(str(project), "outputs/T001/report.csv") == "outputs/T001/report.csv"
    assert (
        normalize_project_file_ref(
            str(project),
            "/workspace/project_data/outputs/T001/report.csv",
        )
        == "outputs/T001/report.csv"
    )
    assert normalize_project_file_ref(str(project), "outputs/T001/missing.csv") is None
    assert normalize_project_file_ref(str(project), str(outside)) is None
    assert normalize_project_file_ref(str(project), "../outside.txt") is None
    assert normalize_project_file_ref(str(project), "outputs/T001/report.csv\n{'msg_type':'display_data'}") is None


def test_existing_project_file_refs_enforces_task_output_scope_and_deduplicates(tmp_path):
    project = tmp_path / "project"
    task_output = project / "outputs" / "T001"
    other_output = project / "outputs" / "T002"
    task_output.mkdir(parents=True)
    other_output.mkdir(parents=True)
    (task_output / "report.csv").write_text("x\n1\n", encoding="utf-8")
    (other_output / "other.csv").write_text("x\n2\n", encoding="utf-8")

    assert existing_project_file_refs(
        str(project),
        [
            "outputs/T001/report.csv",
            "/workspace/project_data/outputs/T001/report.csv",
            "outputs/T002/other.csv",
            "outputs/T001/missing.csv",
        ],
        allowed_rel_dir="outputs/T001",
    ) == ["outputs/T001/report.csv"]
