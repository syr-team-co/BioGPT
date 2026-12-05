from __future__ import annotations

import pytest

from backend.services.biolab.worker import specialist_quick_exec_service as quick_exec


@pytest.mark.parametrize(
    ("language", "code"),
    [
        (
            "python",
            "import pandas as pd\ndf = pd.read_csv('/workspace/project_data/result.csv')\nprint(df.shape)",
        ),
        ("r", "x <- read.csv('/workspace/project_data/result.csv')\nprint(nrow(x))"),
        ("shell", "head -n 5 /workspace/project_data/result.csv"),
    ],
)
def test_validate_quick_exec_accepts_bounded_read_only_inspection(language, code):
    normalized_language, normalized_code = quick_exec.validate_quick_exec(
        language=language,
        code=code,
    )

    assert normalized_language == language
    assert normalized_code == code


@pytest.mark.parametrize(
    ("language", "code", "reason_fragment"),
    [
        ("python", "df.to_csv('/workspace/project_data/out.csv')", "side-effect"),
        ("python", "import numpy as np\nnp.savetxt('out.csv', [1])", "side-effect"),
        ("python", "import subprocess\nsubprocess.run(['ls'])", "module"),
        ("r", "write.csv(x, '/workspace/project_data/out.csv')", "write"),
        ("shell", "rm -f /workspace/project_data/out.csv", "needs a confirmed"),
        ("shell", "ls && pwd", "without pipes"),
        ("shell", "find . -delete", "find options"),
        ("shell", "cat ../../etc/passwd", "escape the project"),
        ("shell", "rg --pre cat pattern .", "rg --pre"),
    ],
)
def test_validate_quick_exec_rejects_side_effects(language, code, reason_fragment):
    with pytest.raises(quick_exec.QuickExecPolicyError, match=reason_fragment):
        quick_exec.validate_quick_exec(language=language, code=code)


def test_execute_quick_exec_runs_in_project_and_records_observer_events(monkeypatch, tmp_path):
    calls: list[dict] = []
    events: list[dict] = []

    class _ContainerManager:
        @staticmethod
        def exec_command(container, command, *, workdir=None):
            calls.append({"container": container, "command": command, "workdir": workdir})
            return 0, "B_cell\t4.25\n"

    def _observe(**kwargs):
        events.append(kwargs)
        return f"obs-{len(events)}"

    monkeypatch.setattr(quick_exec, "_observe_quick_exec", _observe)

    result = quick_exec.execute_specialist_quick_exec(
        container=object(),
        project_path=str(tmp_path),
        specialist_instance_id="spi_robin",
        language="python",
        code="print('B_cell\\t4.25')",
        cwd="/workspace/project_data",
        timeout_seconds=15,
        user_request="查看这个 CSV 中差异最大的细胞",
        gateway_context={"message_id": "msg_1", "session_id": "chat_1"},
        container_manager=_ContainerManager,
    )

    assert result["ok"] is True
    assert result["status"] == "succeeded"
    assert result["stdout"] == "B_cell\t4.25\n"
    assert result["evidence_source"] == "runtime://quick-exec/stdout"
    assert calls[0]["workdir"] == "/workspace/project_data"
    assert "timeout --signal=KILL 15s" in calls[0]["command"]
    assert [event["event_type"] for event in events] == [
        "specialist.quick_exec.started",
        "specialist.quick_exec.succeeded",
    ]
    assert events[-1]["payload"]["stdout"] == "B_cell\t4.25\n"


def test_execute_quick_exec_returns_confirmed_task_fallback_when_policy_rejects(
    monkeypatch,
    tmp_path,
):
    events: list[dict] = []
    monkeypatch.setattr(
        quick_exec,
        "_observe_quick_exec",
        lambda **kwargs: events.append(kwargs) or "obs-rejected",
    )

    result = quick_exec.execute_specialist_quick_exec(
        container=object(),
        project_path=str(tmp_path),
        specialist_instance_id="spi_robin",
        language="shell",
        code="curl https://example.com/data.csv",
        user_request="下载并查看文件",
    )

    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert "project_files" in result["next_step"]
    assert "formal analysis" in result["next_step"]
    assert events[0]["event_type"] == "specialist.quick_exec.rejected"


@pytest.mark.parametrize('language,code', [
    ('python', "root='/workspace/project_data'\nprint(open(root+'/tables/a.csv').read())"),
    ('python', "print('TC/TD10mm', 10 / 2)"),
    ('r', "root <- '/workspace/project_data'; print(read.csv(paste0(root, '/tables/a.csv')))"),
    ('shell', "sed -n '/B_cell/p' outputs/facts.csv"),
])
def test_suffixes_labels_and_patterns_are_not_mistaken_for_file_access(language, code):
    assert quick_exec.validate_quick_exec(language=language, code=code)[1] == code


@pytest.mark.parametrize('language,code', [
    ('python', "print(open('/app/files/Project/data.csv').read())"),
    ('r', "print(read.csv('/app/files/Project/data.csv'))"),
    ('shell', 'head -n 2 /app/files/Project/data.csv'),
])
def test_only_the_bound_host_root_is_mapped(language, code):
    mapped = quick_exec.normalize_code_paths(language, code, '/app/files/Project')
    assert '/workspace/project_data/data.csv' in mapped
    assert quick_exec.normalize_code_paths(language, code, '/app/files/Other') == code


def test_cwd_host_mapping_and_exact_outside_error(tmp_path):
    assert quick_exec._container_workdir(str(tmp_path), str(tmp_path)) == '/workspace/project_data'
    with pytest.raises(quick_exec.QuickExecPolicyError, match='/outside/project'):
        quick_exec._container_workdir(str(tmp_path), '/outside/project')
