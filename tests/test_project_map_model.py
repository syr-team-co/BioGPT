from copy import deepcopy

import pytest

from backend.services.observer.project_map_model import merge_ai_project_map, project_map_view
from backend.services.observer.observer_engine import ObserverEngine
from backend.services.observer.observer_store import ProjectObserverStore, ObserverMilestoneTransitionError


def test_update_preserves_all_goals_and_appends_without_a_batch_gate():
    current = {"map_version": 8, "direction": "Deliver the project", "milestones": [
        {"milestone_id": f"m{i}", "title": f"Goal {i}", "status": "completed" if i < 5 else "pending"}
        for i in range(6)]}
    current["milestones"][0]["completion_review"] = {"status": "accepted"}
    before = deepcopy(current)
    draft = merge_ai_project_map({"direction": "Unrequested expansion", "milestones": [
        {"milestone_id": "m0", "title": "Rewrite accepted goal", "status": "pending"},
        {"milestone_id": "m5", "title": "Finish original goal", "focused": True},
        {"title": "New evidence check"}, {"title": "New comparison"}, {"title": "New figure"},
        {"title": "  New   figure  ", "status": "completed"},
    ]}, current)
    assert current == before
    assert draft["direction"] == current["direction"]
    assert len(draft["milestones"]) == 9
    assert draft["milestones"][0]["title"] == "Goal 0"
    assert draft["milestones"][0]["completion_review"] == {"status": "accepted"}
    assert draft["milestones"][5]["focused"] is True
    assert draft["milestones"][-1]["status"] == "pending"


def test_no_new_goals_is_valid_and_completed_cannot_be_focused():
    current = {"direction": "Done", "milestones": [{"title": "Delivery", "status": "completed", "focused": True}]}
    draft = merge_ai_project_map({"milestones": []}, current)
    assert len(draft["milestones"]) == 1
    assert draft["milestones"][0]["focused"] is False


def test_draft_cannot_forge_identity_claim_or_acceptance():
    draft = merge_ai_project_map({"direction": "Analysis", "milestones": [{
        "milestone_id": "invented", "title": "QC", "status": "completed", "focused": "false",
        "completion_claim": {"evidence": ["fake"]}, "completion_review": {"status": "accepted"}}]})
    assert draft["milestones"] == [{"title": "QC", "status": "pending", "focused": False}]


def test_legacy_map_view_uses_goals_and_focus_without_stale_separate_fields():
    view = project_map_view({"direction": "Deliver", "phase": "Old", "current_task": "Old task",
        "next_step": "Old next", "milestones": [{"title": "QC", "status": "in_progress"}]})
    assert set(view) == {"map_version", "direction", "milestones"}
    assert view["milestones"][0]["focused"] is True
    assert not project_map_view({"milestones": [{"title": "QC", "status": "in_progress", "focused": False}]})["milestones"][0]["focused"]


def test_oversized_update_fails_without_silent_loss():
    with pytest.raises(ValueError, match="no goals were discarded"):
        merge_ai_project_map({"milestones": [{"title": str(i)} for i in range(101)]})


def test_focus_bootstrap_acceptance_and_protected_goals_replay(tmp_path):
    observer = ObserverEngine(store=ProjectObserverStore())
    project = str(tmp_path)
    result = observer.review_specialist_project_map(project_path=project, specialist_instance_id="spec_one",
        expected_map_version=0, review={"bootstrap_map": {"direction": "Deliver",
            "milestones": [{"milestone_id": "m1", "title": "QC", "focused": True},
                           {"milestone_id": "m2", "title": "Compare"}]}})
    assert result["result"] == "bootstrapped"
    observer.review_specialist_project_map(project_path=project, specialist_instance_id="spec_one",
        expected_map_version=1, review={"focus_milestone_ids": ["m2"], "completed_milestones": [
            {"milestone_id": "m1", "evidence": ["outputs/qc.csv"], "reason": "Reviewed QC"}]})
    get_map = lambda: observer.state(project)["specialists"]["spec_one"]["project_map"]
    milestones = get_map()["milestones"]
    assert milestones[0]["status"] == "awaiting_user_acceptance"
    assert milestones[0]["focused"] is False and milestones[1]["focused"] is True
    observer.accept_project_map_milestone(project_path=project, specialist_instance_id="spec_one",
        milestone_id="m1", expected_map_version=2, actor_id="user")
    saved = get_map()
    for items in ([saved["milestones"][1]], [{**saved["milestones"][0], "title": "Changed"}, saved["milestones"][1]]):
        with pytest.raises(ObserverMilestoneTransitionError):
            observer.set_project_map(project_path=project, specialist_instance_id="spec_one", direction="Deliver",
                milestones=items, expected_map_version=3)
    assert observer.rebuild(project)["specialists"]["spec_one"]["project_map"] == saved
    assert saved["milestones"][0]["focused"] is False


def test_unknown_focus_reference_does_not_clear_valid_focus(tmp_path):
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_map(project_path=str(tmp_path), specialist_instance_id="spec_one", direction="Deliver",
        milestones=[{"milestone_id": "m1", "title": "QC", "focused": True}], expected_map_version=0)
    observer.review_specialist_project_map(project_path=str(tmp_path), specialist_instance_id="spec_one",
        expected_map_version=1, review={"focus_milestone_ids": ["invented"]})
    saved = observer.state(str(tmp_path))["specialists"]["spec_one"]["project_map"]
    assert saved["map_version"] == 1 and saved["milestones"][0]["focused"] is True
