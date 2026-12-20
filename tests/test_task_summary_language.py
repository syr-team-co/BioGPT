import copy
import gzip
import json
from pathlib import Path

import pytest
from flask import Blueprint, Flask, jsonify, Response

from backend.services.files import task_summary_language_service as service
from scripts.localize_historical_task_summaries import install, inventory


SOURCE = 'T002 已完成，所有结果已写入：`outputs/T002/data.csv`，共 5 行。'
ENGLISH = 'T002 is complete. All results have been written to `outputs/T002/data.csv`, with 5 rows.'


def write_catalog(project, *, source=SOURCE, english=ENGLISH):
    path = service.catalog_path(str(project))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'schema_version': 1, 'language': 'en', 'entries': [
        {'id': service.text_id(source), 'source': source, 'english': english},
    ]}), encoding='utf-8')
    return path


def test_display_copies_preserve_authoritative_payload_and_identifiers(tmp_path):
    write_catalog(tmp_path)
    payload = {'action_id': 'act_123', 'status': 'completed', 'version': 1,
               'result_review': {'direct_answer': SOURCE, 'key_observations': [SOURCE]},
               'result_digest': {'direct_answer': SOURCE},
               'run_history': [{'summary': SOURCE}], 'outputs': ['outputs/T002/data.csv']}
    original = copy.deepcopy(payload)
    shown = service.english_task_summaries(str(tmp_path), payload)
    assert payload == original
    assert shown['result_review']['direct_answer'] == ENGLISH
    assert shown['result_digest']['direct_answer'] == ENGLISH
    assert shown['result_review']['key_observations'] == [ENGLISH]
    assert shown['run_history'][0]['summary'] == ENGLISH
    for key in ('action_id', 'status', 'version', 'outputs'):
        assert shown[key] == original[key]


@pytest.mark.parametrize('field', ['tool_calls', 'events', 'messages', 'plan',
    'confirmed_plan', 'project_map', 'proposal', 'evidence', 'reference_code'])
def test_original_logs_plans_and_evidence_are_not_translated(tmp_path, field):
    write_catalog(tmp_path)
    payload = {field: [{'summary': SOURCE}], 'summary': SOURCE, 'instruction': SOURCE}
    shown = service.english_task_summaries(str(tmp_path), payload)
    assert shown[field] == payload[field]
    assert shown['instruction'] == SOURCE
    assert shown['summary'] == ENGLISH


def test_unknown_or_changed_summary_is_never_replaced(tmp_path):
    write_catalog(tmp_path)
    assert service.english_task_summaries(str(tmp_path), {'summary': SOURCE + ' changed'}) == {'summary': SOURCE + ' changed'}


def test_missing_invalid_and_updated_catalogs(tmp_path):
    payload = {'summary': SOURCE}
    assert service.english_task_summaries(str(tmp_path), payload) is payload
    path = write_catalog(tmp_path)
    assert service.english_task_summaries(str(tmp_path), payload)['summary'] == ENGLISH
    write_catalog(tmp_path, english=ENGLISH + ' Updated display.')
    assert service.english_task_summaries(str(tmp_path), payload)['summary'].endswith('Updated display.')
    path.write_text('{broken')
    assert service.english_task_summaries(str(tmp_path), payload) is payload
    path.write_text(json.dumps({'schema_version': 1, 'language': 'en', 'entries': [
        {'id': 'wrong-hash', 'source': SOURCE, 'english': ENGLISH}]}))
    assert service.english_task_summaries(str(tmp_path), payload) is payload


def prepare_inventory(root):
    control = root / 'project' / '.biolab'
    control.mkdir(parents=True)
    (control / 'plan.json').write_text(json.dumps({'nodes': [{'summary': SOURCE}]}))
    (control / 'events.jsonl').write_text(json.dumps({'summary': SOURCE}) + '\n')
    data = inventory(root)
    assert len(data['entries']) == 1
    data['entries'][0]['english'] = ENGLISH
    return control, data


def test_install_is_complete_backed_up_and_never_rewrites_source_records(tmp_path):
    control, data = prepare_inventory(tmp_path)
    before = {p: p.read_bytes() for p in control.iterdir()}
    assert install(tmp_path, data) == {'project': 1}
    for path, content in before.items():
        assert path.read_bytes() == content
    backups = list((control / 'localization/backups').glob('*/reviewed_catalog.json'))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text())['entries'][0]['source'] == SOURCE
    assert install(tmp_path, data) == {'project': 1}
    assert len(list((control / 'localization/backups').glob('*/previous_catalog.json'))) == 1


@pytest.mark.parametrize('english', ['', ENGLISH.replace('5 rows', '6 rows'),
    ENGLISH.replace('outputs/T002/data.csv', 'outputs/T003/data.csv')])
def test_install_rejects_missing_translation_changed_paths_or_numbers(tmp_path, english):
    control, data = prepare_inventory(tmp_path)
    data['entries'][0]['english'] = english
    with pytest.raises(ValueError):
        install(tmp_path, data)
    assert not (control / 'localization').exists()


def test_response_boundary_translates_task_json_but_not_audit_or_chat(tmp_path, monkeypatch):
    from backend.routes import file_routes
    monkeypatch.setattr(file_routes, '_project_tree_target', lambda project: (Path(project), Path(project)))
    write_catalog(tmp_path)
    app = Flask(__name__)
    bp = Blueprint('project_flow', __name__)
    body = {'summary': SOURCE}

    @bp.route('/plan')
    def plan():
        return jsonify(body)

    @bp.route('/events')
    def events():
        return jsonify(body)

    @bp.route('/stream')
    def stream():
        return Response(iter(['data: original\n\n']), mimetype='text/event-stream')

    @app.route('/chat')
    def chat():
        return jsonify(body)

    app.register_blueprint(bp)
    service.install_task_summary_display(app)
    client = app.test_client()
    query = {'project_path': str(tmp_path)}
    assert client.get('/plan', query_string=query).json['summary'] == ENGLISH
    assert client.get('/events', query_string=query).json['summary'] == SOURCE
    assert client.get('/chat', query_string=query).json['summary'] == SOURCE
    assert client.get('/stream', query_string=query).data == b'data: original\n\n'
    assert body == {'summary': SOURCE}


@pytest.mark.parametrize('view', ['canvas', 'card'])
@pytest.mark.parametrize('localized', [False, True])
def test_project_flow_compresses_after_display_summary(tmp_path, monkeypatch, view, localized):
    from backend.routes import file_routes, project_flow_routes
    from backend.services.mapcore import binding, views

    if localized:
        write_catalog(tmp_path)
    body = {'summary': SOURCE, 'plan': {'summary': SOURCE}, 'title': 'a' * 2500}
    monkeypatch.setattr(binding, 'resolve', lambda folder: object())
    monkeypatch.setattr(views, 'project_flow', lambda *a, **kw: body)
    monkeypatch.setattr(file_routes, '_project_tree_target', lambda project: (tmp_path, tmp_path))
    app = Flask(__name__)
    app.testing = True
    app.register_blueprint(project_flow_routes.project_flow_bp)
    service.install_task_summary_display(app)
    client = app.test_client()
    query = {'folder': str(tmp_path), 'view': view, 'action_id': 'fixture'}
    url = '/api/biolab/project-flow/plan'
    packed = client.get(url, query_string=query, headers={'Accept-Encoding': 'gzip'})
    assert packed.status_code == 200
    assert packed.headers['Content-Encoding'] == 'gzip'
    assert 'Accept-Encoding' in packed.vary
    assert packed.cache_control.no_store
    plain = client.get(url, query_string=query, headers={'Accept-Encoding': 'gzip;q=0'})
    assert 'Content-Encoding' not in plain.headers
    assert json.loads(gzip.decompress(packed.data)) == plain.json
    assert plain.json['data'] == {**body, 'summary': ENGLISH if localized else SOURCE}
    assert body['summary'] == SOURCE and body['plan']['summary'] == SOURCE
