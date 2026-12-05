from copy import deepcopy
from pathlib import Path

import pytest

from test_task_bundle_service import proposal, confirm, complete, bundle_client
from backend.services.files import task_bundle_service as bundles
from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.specialist import task_planning_service as planning


def change(action, *, scale="minor", title="Add a comparison plot"):
    return {
        "scale": scale, "reason": "Preserve the calculation and improve the presentation",
        "reuse": ["Verified result table"], "recompute": ["Plot rendering"],
        "add": ["Comparison plot"], "replace": ["Palette"], "delete": ["Redundant legend"],
        "plan": {"title": title, "instruction": title,
                 "specialist_plan": ["Read prior results", "Render and check the plot"],
                 "inputs": [], "expected_outputs": ["plots/comparison.png"],
                 "completion_criteria": ["Plot is readable and reflects the table"],
                 "code_provenance": {"mode": "self_written", "references": []}, "risk_level": "standard"},
    }


@pytest.mark.parametrize("status,scale,intent", [
    ("awaiting_confirmation", "minor", "rerun"), ("completed", "minor", "revise"),
    ("completed", "major", "revise"), ("completed", "full", "rerun"),
    ("failed", "major", "revise"), ("running", "minor", "resume"),
])
def test_specialist_classifies_scope_and_operations(status, scale, intent):
    previous = {"status": status, "execution_run_id": "exe_old"}
    raw = change(previous, scale=scale)
    raw["plan"].update(status="completed", action_id="evil", delivery_version=99)
    result = planning.validate_proposal(raw, previous, "modify")
    assert result["plan"]["execution_intent"] == intent
    assert result["add"] and result["replace"] and result["delete"]
    assert not {"status", "action_id", "delivery_version"} & result["plan"].keys()


def start(project, action, **extra):
    state = bundles.read_task(str(project), action["action_id"])
    from backend.services.session.project_task_tool_service import project_tasks
    result = project_tasks(str(project), scope_key="worker:42", specialist_instance_id=state["specialist_instance_id"],
        chat_run_id="chr_test", operation="regenerate_plan" if extra.get("operation") == "regenerate" else "plan_change",
        target_action_id=action["action_id"], expected_target_version=action["version"],
        request=extra.get("request", "Improve colors and add a plot"), proposal=change(action))
    assert result["status"] == "proposal_ready"
    return f"/api/files/tasks/{action['action_id']}/planning/{result['planning_run_id']}"


def test_planning_cancel_leaves_action_and_results_untouched(tmp_path, bundle_client):
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    action = session["current_action"]
    path = tmp_path / action["expected_outputs"][0]
    before = path.read_bytes()
    url = start(tmp_path, action)
    assert sessions.get_execution_action(str(tmp_path), session["session_id"], action["action_id"]) == action
    assert bundle_client.get(url).get_json()["data"]["draft"]["status"] == "ready"
    assert bundle_client.delete(url, json={}).status_code == 200
    assert bundle_client.post(url + "/apply", json={}).status_code == 409
    assert sessions.get_execution_action(str(tmp_path), session["session_id"], action["action_id"]) == action
    assert path.read_bytes() == before


def test_apply_is_confirmable_same_card_and_idempotent(tmp_path, bundle_client):
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    old = session["current_action"]
    url = start(tmp_path, old)
    response = bundle_client.post(url + "/apply", json={})
    assert response.status_code == 200, response.get_json()
    action = sessions.get_execution_action(str(tmp_path), session["session_id"], old["action_id"])
    assert action["status"] == "awaiting_confirmation"
    assert action["delivery_version"] == 2
    assert action["output_dir"].startswith(old["task_root_dir"] + "/revisions/v2/")
    assert action["base_execution_run_id"] == old["execution_run_id"]
    assert action["change_assessment"]["scale"] == "minor"
    assert (tmp_path / old["expected_outputs"][0]).is_file()
    assert bundle_client.post(url + "/apply", json={}).status_code == 200
    assert sessions.get_execution_action(str(tmp_path), session["session_id"], old["action_id"])["version"] == action["version"]
    confirm(tmp_path, sessions.get_execution_session(str(tmp_path), session["session_id"]))


def test_stale_draft_and_failed_preparation_preserve_original(tmp_path, bundle_client, monkeypatch):
    from backend.routes import task_bundle_routes
    session = proposal(tmp_path)
    old = session["current_action"]
    url = start(tmp_path, old)
    before = bundles.read_task(str(tmp_path), old["action_id"])["plan"]
    monkeypatch.setattr(task_bundle_routes, "_prepare", lambda *a, **kw: (_ for _ in ()).throw(ValueError("rejected")))
    assert bundle_client.post(url + "/apply", json={}).status_code == 409
    assert bundles.read_task(str(tmp_path), old["action_id"])["plan"] == before
    proposal(tmp_path, title="Someone else's edit", replacement=old)
    response = bundle_client.post(url + "/apply", json={})
    assert response.status_code == 409 and "changed" in response.get_json()["msg"]


def test_regenerate_does_not_execute_or_add_attempt(tmp_path, bundle_client):
    session = proposal(tmp_path)
    old = session["current_action"]
    url = start(tmp_path, old, operation="regenerate", request="")
    assert bundle_client.post(url + "/apply", json={}).status_code == 200
    action = sessions.get_execution_action(str(tmp_path), session["session_id"], old["action_id"])
    assert action["delivery_version"] == 1 and action["attempt_no"] == old["attempt_no"]
    assert action["execution_run_id"] == old["execution_run_id"]
    assert action["status"] == "awaiting_confirmation"


def test_rerun_keeps_edition_and_pending_edit_keeps_edition_folder(tmp_path, bundle_client):
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    old = session["current_action"]
    state = bundles.read_task(str(tmp_path), old["action_id"])
    response = bundle_client.post(f"/api/files/tasks/{old['action_id']}/prepare", json={
        "expected_plan_version": state["plan_version"], "execution_intent": "rerun"})
    assert response.status_code == 200, response.get_json()
    new = sessions.get_execution_action(str(tmp_path), session["session_id"], old["action_id"])
    assert new["delivery_version"] == 1
    assert new["attempt_no"] == old["attempt_no"] + 1
    completed = complete(tmp_path, confirm(tmp_path, sessions.get_execution_session(str(tmp_path), session["session_id"])))
    edition = proposal(tmp_path, title="New parameters", replacement=completed["current_action"])["current_action"]
    assert edition["delivery_version"] == 2
    edited = proposal(tmp_path, title="New parameters and plots", replacement=edition)["current_action"]
    assert edited["output_dir"] == edition["output_dir"]
    assert edited["execution_run_id"] == edition["execution_run_id"]


def test_withdraw_launch_revokes_authorization_without_deleting(tmp_path):
    session = confirm(tmp_path, proposal(tmp_path))
    action = session["current_action"]
    args = (str(tmp_path), session["session_id"], action["action_id"], action["execution_run_id"], action["version"])
    withdrawn = sessions.withdraw_execution_action(*args)["current_action"]
    assert withdrawn["status"] == "awaiting_confirmation" and withdrawn["version"] > action["version"]
    assert not sessions.get_confirmed_execution_action_authorization(
        sessions.get_execution_session(str(tmp_path), session["session_id"]), action["action_id"])
    assert (tmp_path / action["task_root_dir"]).is_dir()
    with pytest.raises(ValueError):
        sessions.withdraw_execution_action(*args)
    confirmed = confirm(tmp_path, sessions.get_execution_session(str(tmp_path), session["session_id"]))
    sessions.reserve_execution_runtime_slot(str(tmp_path), session["session_id"], action["action_id"])
    with pytest.raises(ValueError, match="dispatched"):
        sessions.withdraw_execution_action(str(tmp_path), session["session_id"], action["action_id"],
            confirmed["current_action"]["execution_run_id"], confirmed["current_action"]["version"])


def test_paused_change_releases_old_loop_before_preparing(tmp_path, bundle_client, monkeypatch):
    from backend.routes import worker_routes
    session = confirm(tmp_path, proposal(tmp_path))
    old = session["current_action"]
    project, sid, aid = str(tmp_path), session["session_id"], old["action_id"]
    sessions.update_execution_action_status(project, sid, aid, status="running", execution_run_id=old["execution_run_id"])
    # A requested pause alone is not editable.
    rejected = bundle_client.post(f"/api/files/tasks/{aid}/planning", json={
        "expected_action_version": old["version"], "request": "Add a plot"})
    assert rejected.status_code == 409
    sessions.set_execution_action_pause(project, sid, aid, paused=True,
        expected_action_version=old["version"], actor_id="test", pause_token="test_pause")
    sessions.acknowledge_execution_action_pause(project, sid, aid, old["execution_run_id"], "test_pause")
    url = start(tmp_path, old)
    released = []
    def release(*args):
        assert sessions.get_execution_action(project, sid, aid)["pause_state"] == "paused"
        released.append(args)
        sessions.update_execution_action_status(project, sid, aid, status="cancelled", execution_run_id=old["execution_run_id"])
    monkeypatch.setattr(worker_routes, "_release_paused_execution", release)
    response = bundle_client.post(url + "/apply", json={})
    assert response.status_code == 200, response.get_json()
    new = sessions.get_execution_action(project, sid, aid)
    assert released and new["delivery_version"] == 1 and new["execution_intent"] == "resume"
    assert new["base_execution_run_id"] == old["execution_run_id"]
    assert new["status"] == "awaiting_confirmation" and new["execution_run_id"] != old["execution_run_id"]


@pytest.mark.parametrize("provider", ["", "openai_codex_oauth"])
def test_change_is_submitted_in_normal_chat_loop_without_second_ai(tmp_path, monkeypatch, provider):
    import json
    from backend.routes import worker_routes as routes
    session = proposal(tmp_path)
    action = session["current_action"]
    context = planning.chat_context(str(tmp_path), action["action_id"])
    calls = []
    def model(**kw):
        messages = kw['kwargs']['messages']
        calls.append(deepcopy(messages))
        assert any(m['content'] == 'Earlier discussion with this Specialist' for m in messages)
        if len(calls) == 1:
            legacy = change(action)
            args = {'operation': 'plan_change', 'target_action_id': action['action_id'],
                    'expected_target_version': action['version'], 'request': 'Use new colors',
                    'proposal': {'change_summary': legacy['reason'], 'execution_strategy': 'reuse',
                                 'plan': legacy['plan']}}
            return ((json.dumps({'tool': 'project_tasks', 'args': args}), []) if provider else
                    ('', [{'id':'call_change','type':'function','function':{'name':'project_tasks','arguments':json.dumps(args)}}]))
        pytest.fail('A saved proposal ends the turn without a second model call')
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', model)
    receipts = []
    reply = routes._run_worker_chat_completion(client=object(), model_name='test', provider_type=provider,
        messages=[{'role':'system','content':'The same Specialist'}, {'role':'assistant','content':'Earlier discussion with this Specialist'},
                  {'role':'user','content':'Use new colors'}], current_folder=str(tmp_path), worker_id=42,
        worker_name='Test', worker_type='Python', specialist_instance_id=session['specialist_instance_id'],
        chat_run_id='chr_normal', gateway_context={'task_plan_context':context}, change_proposals=receipts)
    assert len(calls) == 1 and 'Change proposal saved' in reply
    assert receipts[0]['status'] == 'proposal_ready'
    draft, run = planning.read(str(tmp_path), action['action_id'], receipts[0]['planning_run_id'])
    assert draft['chat_run_id'] == 'chr_normal' and draft['source'] == 'specialist_chat'
    assert run['status'] == 'completed'
    assert sessions.get_execution_action(str(tmp_path), session['session_id'], action['action_id']) == action


@pytest.mark.parametrize('tool,args', [
    ('project_files', {'operation':'write','path':'unsafe','content':'bad'}),
    ('quick_exec', {'code':'write()'}), ('submit_plan', {}), ('write_specialist_file', {}),
    ('project_tasks', {'operation':'merge'}), ('cancel_execution_action', {}),
    ('project_tasks', {'operation':'plan_change','target_action_id':'other','expected_target_version':1}),
])
def test_change_chat_denies_mutations_and_wrong_target(tmp_path, tool, args):
    from backend.routes import worker_routes as routes
    session = proposal(tmp_path)
    action = session['current_action']
    context = planning.chat_context(str(tmp_path), action['action_id'])
    result = routes._execute_worker_tool(tool_name=tool, tool_args=args, current_folder=str(tmp_path),
        worker_id=42, worker_type='Python', worker_name='Test', specialist_instance_id=session['specialist_instance_id'],
        gateway_context={'task_plan_context':context})
    assert not result['ok'] and result['status'] == 'rejected'
    assert not (tmp_path / 'unsafe').exists()


def test_latest_proposal_replaces_draft_not_action(tmp_path, bundle_client):
    session = proposal(tmp_path)
    action = session['current_action']
    first_url = start(tmp_path, action)
    changed = change(action, title='Another plot')
    result = planning.submit_proposal(str(tmp_path), action['action_id'],
        specialist_instance_id=session['specialist_instance_id'], expected_version=action['version'], proposal=changed)
    assert bundle_client.post(first_url + '/apply', json={}).status_code == 409
    assert sessions.get_execution_action(str(tmp_path), session['session_id'], action['action_id']) == action
    repeated = planning.submit_proposal(str(tmp_path), action['action_id'],
        specialist_instance_id=session['specialist_instance_id'], expected_version=action['version'], proposal=changed)
    assert repeated['planning_run_id'] == result['planning_run_id']


def test_missing_malformed_wrong_specialist_and_stale_proposals_do_not_write(tmp_path):
    from backend.services.session.project_task_tool_service import project_tasks
    session = proposal(tmp_path)
    action = session['current_action']
    common = dict(scope_key='worker:42', specialist_instance_id=session['specialist_instance_id'],
                  operation='plan_change', target_action_id=action['action_id'], expected_target_version=action['version'])
    with pytest.raises(ValueError, match='complete proposal'):
        project_tasks(str(tmp_path), **common)
    forged = change(action)
    forged['plan']['status'] = 'completed'
    with pytest.raises(ValueError, match='Invalid submit_plan'):
        project_tasks(str(tmp_path), **common, proposal=forged)
    with pytest.raises(ValueError, match='assigned'):
        project_tasks(str(tmp_path), **{**common, 'specialist_instance_id':'spi_other'}, proposal=change(action))
    with pytest.raises(ValueError, match='changed'):
        project_tasks(str(tmp_path), **{**common, 'expected_target_version':9}, proposal=change(action))
    assert not bundles.read_task(str(tmp_path), action['action_id']).get('planning_run_id')
    assert sessions.get_execution_action(str(tmp_path), session['session_id'], action['action_id']) == action


def test_legacy_planning_entry_dispatches_visible_chat(tmp_path, bundle_client, monkeypatch):
    from flask import request, jsonify
    from backend.routes import worker_routes as routes
    session = proposal(tmp_path)
    seen = []
    def start_chat():
        payload = request.get_json()
        seen.append(payload)
        assert routes._specialist_chat_conversation_id(payload) == 'specialist:worker:42'
        return jsonify({'code':202, 'data':{'run':{'run_id':'chr_visible'}}}), 202
    monkeypatch.setattr(routes, 'start_worker_chat_run_endpoint', start_chat)
    response = bundle_client.post(f"/api/files/tasks/{session['current_action']['action_id']}/planning", json={
        'expected_action_version':1,'request':'Improve the colors'})
    assert response.status_code == 200
    assert seen[0]['task_plan_context']['action_id'] == session['current_action']['action_id']
    assert 'Improve the colors' in seen[0]['message']
    assert not hasattr(planning, 'generate')


@pytest.mark.parametrize('bundle_run_id', [None, 'outdated_bundle_projection'])
def test_legacy_proposal_uses_authoritative_session_and_read_only_review(tmp_path, bundle_client, monkeypatch, bundle_run_id):
    from backend.services.files.task_update_service import project_updates
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    action = session['current_action']
    url = start(tmp_path, action)
    state = bundles.read_task(str(tmp_path), action['action_id'], refresh=False)
    draft_path = planning._draft_path(str(tmp_path), action['action_id'], state['planning_run_id'])
    draft = bundles.read_json(draft_path)
    legacy_id = 'legacy_' + action['action_id']
    session = sessions._put_execution_action(session, {**action, 'execution_run_id': legacy_id})
    bundles.write_json(Path(sessions.execution_session_file_path(str(tmp_path), session['session_id'])), session)
    state['current_execution_run_id'] = bundle_run_id
    bundles._save_state(str(tmp_path), state)
    draft['execution_run_id'] = legacy_id
    bundles.write_json(draft_path, draft)
    before = {str(p.relative_to(tmp_path)): (p.read_bytes(), p.stat().st_mtime_ns)
              for p in tmp_path.rglob('*') if p.is_file()}
    with monkeypatch.context() as readonly:
        def unexpected_write(*args, **kwargs):
            pytest.fail('Proposal polling must not write or migrate project data')
        readonly.setattr(bundles, '_save_state', unexpected_write)
        readonly.setattr(bundles, 'write_json', unexpected_write)
        readonly.setattr(sessions, 'get_execution_session', unexpected_write)
        assert planning.hint(str(tmp_path), state) == 'ready'
        fetched, run = planning.read(str(tmp_path), action['action_id'], draft['run_id'])
        assert fetched == draft and run['can_apply'] and run['proposal_status'] == 'ready'
        update = project_updates(str(tmp_path))[action['action_id']]
        assert update['current_execution_run_id'] == legacy_id
        assert update['planning_status'] == 'ready'
        assert update['planning_run_id'] == draft['run_id']
        assert update['planning_error'] == ''
    after = {str(p.relative_to(tmp_path)): (p.read_bytes(), p.stat().st_mtime_ns)
             for p in tmp_path.rglob('*') if p.is_file()}
    assert after == before
    assert planning.assert_base(str(tmp_path), draft)[1]['execution_run_id'] == legacy_id
    assert bundle_client.get(url).get_json()['data']['run']['can_apply'] is True
    assert bundle_client.post(url + '/apply', json={}).status_code == 200


@pytest.mark.parametrize('changed', ['action_version', 'execution_run_id', 'plan_version', 'plan_hash', 'portable_plan', 'superseded'])
def test_review_and_apply_share_all_stale_guards(tmp_path, bundle_client, changed):
    session = proposal(tmp_path)
    action = session['current_action']
    url = start(tmp_path, action)
    state = bundles.read_task(str(tmp_path), action['action_id'], refresh=False)
    draft = bundles.read_json(planning._draft_path(str(tmp_path), action['action_id'], state['planning_run_id']))
    if changed in {'action_version', 'execution_run_id'}:
        patch = {'version': action['version'] + 1} if changed == 'action_version' else {'execution_run_id': 'exe_new'}
        session = sessions._put_execution_action(session, {**action, **patch})
        bundles.write_json(Path(sessions.execution_session_file_path(str(tmp_path), session['session_id'])), session)
    elif changed == 'portable_plan':
        card = tmp_path / state['root_dir'] / 'task_card.json'
        bundles.write_json(card, {**bundles.read_json(card), 'title': 'Edited outside the proposal'})
    elif changed == 'plan_hash':
        draft['plan_hash'] = 'old_plan_hash'
        bundles.write_json(planning._draft_path(str(tmp_path), action['action_id'], draft['run_id']), draft)
    else:
        state['plan_version' if changed == 'plan_version' else 'planning_run_id'] = (
            state['plan_version'] + 1 if changed == 'plan_version' else 'proposal_new')
        bundles._save_state(str(tmp_path), state)
    fetched = bundle_client.get(url).get_json()['data']
    assert fetched['draft']['proposal'] == draft['proposal'], 'Stale proposals remain readable'
    assert fetched['run']['proposal_status'] == 'stale'
    assert fetched['run']['can_apply'] is False
    assert fetched['run']['proposal_error']
    assert planning.chat_context(str(tmp_path), action['action_id'])['pending_proposal'] is None
    assert bundle_client.post(url + '/apply', json={}).status_code == 409


def test_failed_and_unreadable_proposals_remain_visible(tmp_path, bundle_client):
    session = proposal(tmp_path)
    action = session['current_action']
    url = start(tmp_path, action)
    state = bundles.read_task(str(tmp_path), action['action_id'], refresh=False)
    path = planning._draft_path(str(tmp_path), action['action_id'], state['planning_run_id'])
    draft = bundles.read_json(path)
    bundles.write_json(path, {**draft, 'status': 'failed', 'error': 'Planner unavailable'})
    hints = planning.hint_details(str(tmp_path), state)
    assert hints == {'planning_status': 'failed', 'planning_run_id': draft['run_id'],
                     'planning_error': 'Planner unavailable'}
    assert bundle_client.get(url).get_json()['data']['run']['can_apply'] is False
    path.unlink()
    hints = planning.hint_details(str(tmp_path), state)
    assert hints['planning_status'] == 'failed' and hints['planning_run_id'] == draft['run_id']
    assert 'not found' in hints['planning_error']


def test_read_only_proposal_review_requires_existing_session(tmp_path):
    session = proposal(tmp_path)
    action = session['current_action']
    start(tmp_path, action)
    state = bundles.read_task(str(tmp_path), action['action_id'], refresh=False)
    state['session_id'] = 'exec_missing'
    bundles._save_state(str(tmp_path), state)
    hints = planning.hint_details(str(tmp_path), state)
    assert hints['planning_status'] == 'stale' and 'Session is missing' in hints['planning_error']
    assert not list(tmp_path.rglob('exec_missing'))


def test_update_poll_reads_each_shared_session_once_without_global_stale_cache(tmp_path, monkeypatch):
    from backend.services.files.task_update_service import project_updates
    first_session = proposal(tmp_path)
    first = first_session['current_action']
    start(tmp_path, first)
    second_session = proposal(tmp_path, title='Another task')
    second = second_session['current_action']
    start(tmp_path, second)
    assert first_session['session_id'] == second_session['session_id']
    calls = []
    original_read = bundles.read_json
    def track(path):
        if path.name == 'session.json':
            calls.append(path)
        return original_read(path)
    monkeypatch.setattr(bundles, 'read_json', track)
    result = project_updates(str(tmp_path))
    assert len(calls) == 1
    assert result[first['action_id']]['planning_status'] == 'ready'
    assert result[second['action_id']]['planning_status'] == 'ready'
    session_path = Path(sessions.execution_session_file_path(str(tmp_path), second_session['session_id']))
    fresh = original_read(session_path)
    bundles.write_json(session_path, sessions._put_execution_action(fresh, {**second, 'version': second['version'] + 1}))
    result = project_updates(str(tmp_path))
    assert len(calls) == 2
    assert result[second['action_id']]['planning_status'] == 'stale'
