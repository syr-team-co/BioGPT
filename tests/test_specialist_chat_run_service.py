from __future__ import annotations

from backend.services.session.specialist_chat_run_service import (
    SpecialistChatRunConflictError,
    SpecialistChatRunService,
)


def test_chat_run_persists_partial_reply_and_user_abort(tmp_path):
    service = SpecialistChatRunService(max_workers=1)
    run = service.create(
        str(tmp_path),
        conversation_id="specialist:robin",
        worker_type="scRNAseqSeurat",
        worker_name="Robin",
        request_message="开始分析",
    )
    run_id = run["run_id"]
    running = service.mark_running(
        str(tmp_path),
        run_id,
        gateway_session_id="ses_chat",
        specialist_instance_id="spi_robin",
        worker_id=239,
        roster_entry_id="rw_robin",
    )
    assert running["roster_entry_id"] == "rw_robin"
    assert running["specialist_instance_id"] == "spi_robin"

    callbacks: list[str] = []
    service.add_cancel_callback(run_id, lambda: callbacks.append("cancelled"))
    service.update_partial(str(tmp_path), run_id, "正在检查输入文件")
    aborted = service.abort(str(tmp_path), run_id, reason="User pressed Stop")

    assert aborted["status"] == "aborted"
    assert aborted["partial_content"] == "正在检查输入文件"
    assert aborted["abort_reason"] == "User pressed Stop"
    assert callbacks == ["cancelled"]
    assert service.is_cancel_requested(run_id) is True
    assert service.get(str(tmp_path), run_id)["status"] == "aborted"


def test_chat_run_allows_only_one_active_turn_per_conversation(tmp_path):
    service = SpecialistChatRunService(max_workers=1)
    first = service.create(
        str(tmp_path),
        conversation_id="specialist:robin",
        worker_type="Python Specialist",
    )

    try:
        service.create(
            str(tmp_path),
            conversation_id="specialist:robin",
            worker_type="Python Specialist",
        )
    except SpecialistChatRunConflictError as exc:
        assert exc.run["run_id"] == first["run_id"]
    else:
        raise AssertionError("A second active Chat Run should be rejected")

    service.abort(str(tmp_path), first["run_id"])
    second = service.create(
        str(tmp_path),
        conversation_id="specialist:robin",
        worker_type="Python Specialist",
    )
    assert second["run_id"] != first["run_id"]


def test_completed_chat_run_cannot_be_regressed_by_late_progress(tmp_path):
    service = SpecialistChatRunService(max_workers=1)
    run = service.create(
        str(tmp_path),
        conversation_id="specialist:robin",
        worker_type="Python Specialist",
    )
    run_id = run["run_id"]
    service.mark_running(str(tmp_path), run_id)
    service.complete(
        str(tmp_path),
        run_id,
        result={"content": "最终答复"},
    )

    late = service.update_partial(str(tmp_path), run_id, "迟到的流式片段")

    assert late["status"] == "completed"
    assert late["partial_content"] == "最终答复"


def test_activity_is_separate_from_reply_and_cannot_regress_terminal_state(tmp_path):
    service = SpecialistChatRunService(max_workers=1)
    run = service.create(str(tmp_path), conversation_id='progress-only', worker_type='Test')
    rid = run['run_id']
    service.mark_running(str(tmp_path), rid)
    activity = {'phase':'tool', 'tool_name':'submit_plan', 'message':'正在保存任务规划…', 'step':2}
    updated = service.update_activity(str(tmp_path), rid, activity)
    assert updated['partial_content'] == ''
    assert service.get(str(tmp_path), rid)['activity'] == activity
    from backend.routes.worker_routes import _specialist_chat_run_public
    public = _specialist_chat_run_public(updated)
    assert public['activity'] == activity and public['partial_content'] == ''
    service.abort(str(tmp_path), rid)
    late = service.update_activity(str(tmp_path), rid, {'phase':'finishing', 'message':'Done'})
    assert late['status'] == 'aborted' and late['activity'] == activity
    assert late['partial_content'] == ''  # status is never saved as assistant prose


def test_model_progress_metadata_survives_to_public_chat_snapshot(tmp_path):
    service = SpecialistChatRunService(max_workers=1)
    run = service.create(str(tmp_path), conversation_id='model-progress', worker_type='Test')
    activity = {'phase': 'streaming', 'message': 'Codex is generating a response.',
                'request_phase': 'streaming', 'step': 3, 'attempt': 2, 'max_attempts': 30,
                'elapsed_seconds': 12.5}
    updated = service.update_activity(str(tmp_path), run['run_id'], activity)
    assert updated['activity'] == activity and updated['partial_content'] == ''
