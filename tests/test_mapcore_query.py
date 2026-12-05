import json

import pytest
from test_mapcore_store import put
from test_mapcore_store import store as mapcore_store_fixture

from backend.services.mapcore.events import Actor
from backend.services.mapcore.query import HiResQuery

store = mapcore_store_fixture


def test_shared_task_search_is_literal_and_ambiguous_matches_remain_visible(store):
    put(store, "cnv", owner_id="cnv", display_id="T013", payload={"title": "100% CNV results"})
    put(store, "robin", display_id="T008", payload={"title": "CNV comparison"})
    query = HiResQuery(store)
    assert query.query("p1", view="tasks", query="T013")["items"][0]["entity_id"] == "cnv"
    assert len(query.query("p1", view="tasks", query="CNV")["items"]) == 2
    assert len(query.query("p1", view="tasks", query="%")["items"]) == 1
    assert query.query("p2", view="tasks")["items"] == []


def test_detail_continuation_pins_revision_and_redacts_internal_authority(store):
    put(
        store,
        payload={
            "title": "Original",
            "plan": "large" * 2000,
            "runtime_authorization": {"token": "DO_NOT_EXPOSE"},
        },
    )
    query = HiResQuery(store)
    first = query.query("p1", view="detail", entity_id="t1")
    put(store, revision=1, event_type="task.plan_updated", payload={"title": "Updated"})
    assert first["next_offset"] and first["revision"] == 1
    with pytest.raises(ValueError, match="revision"):
        query.query("p1", view="detail", entity_id="t1", offset=first["next_offset"])
    second = query.query(
        "p1", view="detail", entity_id="t1", revision=1, offset=first["next_offset"]
    )
    complete = first["page"] + second["page"]
    assert json.loads(complete)["title"] == "Original" and "DO_NOT_EXPOSE" not in complete
    assert query.query("p1", view="versions", entity_id="t1")["items"][0]["revision"] == 2


def test_artifacts_return_locations_and_run_provenance_without_file_bodies(store):
    store.put_entity(
        "p1",
        "artifact",
        "a1",
        {
            "path": "moved/report.md",
            "producer_action_id": "t1",
            "producer_execution_run_id": "run1",
            "availability": "available",
            "content": "HUGE CONTENT",
        },
        expected_revision=0,
        actor=Actor("system", "file-service"),
        event_type="artifact.registered",
        idempotency_key="a1",
    )
    result = HiResQuery(store).query("p1", view="artifacts", entity_id="t1")
    assert result["items"][0]["path"] == "moved/report.md"
    assert result["items"][0]["producer_execution_run_id"] == "run1"
    assert "HUGE CONTENT" not in str(result)
    assert HiResQuery(store).query("p1", view="artifacts", entity_id="other")["items"] == []


def test_query_never_acknowledges_chat_or_expands_all_plans(store):
    from backend.services.mapcore.awareness import ChatSubscription, ProjectAwareness

    awareness = ProjectAwareness(store)
    chat = ChatSubscription("chat-robin", "robin")
    put(store, payload={"title": "Task", "instruction": "LONG PLAN" * 1000})
    notice = awareness.prepare("p1", chat)
    query = HiResQuery(store)
    for view in ("outline", "tasks", "dependencies", "goals", "changes"):
        assert "LONG PLAN" not in str(query.query("p1", specialist_id="robin", view=view))
    assert awareness.cursor("p1", chat)["acknowledged_through"] == 0
    assert awareness.prepare("p1", chat) == notice


def test_artifact_query_filters_producer_tasks_before_pagination(store):
    put(store, 't25', display_id='T025', payload={'title': 'Epithelial 100% plots'})
    put(store, 't8', display_id='T008', payload={'title': 'Earlier T025 comparison'})
    put(store, 'other-project', project='p2', display_id='T025')
    for project, key, producer, path in [
        ('p1', 'a0', 't8', 'outputs/T025_misleading_name.pdf'),
        ('p1', 'a1', 't25', 'moved/new_name.pdf'),
        ('p1', 'a2', 't25', 'elsewhere/data.csv'),
        ('p2', 'a3', 'other-project', 'other-project/figure.pdf'),
    ]:
        store.put_entity(project, 'artifact', key, {'producer_action_id': producer, 'path': path,
            'availability': 'available'}, expected_revision=0, actor=Actor('system', 'files'),
            event_type='artifact.registered', idempotency_key=key)
    q = HiResQuery(store)
    first = q.query('p1', view='artifacts', query='T025', limit=1)
    second = q.query('p1', view='artifacts', query='T025', offset=first['next_offset'], limit=1)
    assert [first['items'][0]['entity_id'], second['items'][0]['entity_id']] == ['a1', 'a2']
    assert second['next_offset'] is None
    for selector in ['t25', 'Epithelial', '%']:
        assert {r['entity_id'] for r in q.query('p1', view='artifacts', query=selector)['items']} == {'a1', 'a2'}
    assert q.query('p1', view='artifacts', query='T999')['items'] == []
    assert q.query('p1', view='artifacts', query='T025', entity_id='t8')['items'] == []
    assert len(q.query('p1', view='artifacts')['items']) == 3
    assert [r['entity_id'] for r in q.query('p2', view='artifacts', query='T025')['items']] == ['a3']
