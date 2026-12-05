import pytest

from backend.services.session.plan_input_paths import normalize_input_paths
from backend.services.session.plan_submission_service import validate_submission
from backend.services.session.task_unit_protocol import assemble_scope
from backend.services.mapcore.planning_dependencies import relative_path


@pytest.mark.parametrize('path', [
    'outputs/T024/objects/result.rds', '/workspace/project_data/outputs/T024',
    './data folder', 'clinical notes.docx', '/app/files/project/my data',
    'data/样本信息.csv', '.', 'artifact://art_legacy',
])
def test_concrete_paths_and_legacy_ids(path):
    assert normalize_input_paths([path, path]) == [path]


@pytest.mark.parametrize('path', [
    'T024 epithelial reclustered Seurat object and result tables',
    'T008 annotation references', 'T024 object and cluster/QC tables', 'T024',
    'outputs/*/report.md', 'https://example.com/data.csv', '../data.csv',
    'outputs/../data.csv', 'data.csv\nother.csv',
])
def test_new_and_updated_plans_reject_prose_without_a_fake_receipt(path):
    plan = {'title': 'Inspect', 'specialist_plan': ['Inspect the input'], 'inputs': [path]}
    with pytest.raises(ValueError, match='exact file/folder path'):
        validate_submission({'plan': plan})
    with pytest.raises(ValueError, match='exact file/folder path'):
        assemble_scope({'plan': plan})
    assert relative_path(path) is None


def test_mounted_paths_resolve_to_same_dependency_path():
    assert relative_path('/workspace/project_data/outputs/T024/data.csv') == 'outputs/T024/data.csv'
    assert relative_path('/app/files/demo/outputs/T024', '/app/files/demo') == 'outputs/T024'


def test_output_root_names_do_not_loosen_input_path_validation():
    assert relative_path('plots') is None
    assert relative_path('plots', allow_root_name=True) == 'plots'
    assert relative_path('README', allow_root_name=True) == 'README'
    for path in ['../other', '/tmp/other', 'C:/other', 'plots/*', 'a\nb']:
        assert relative_path(path, allow_root_name=True) is None
