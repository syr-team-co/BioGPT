"""Real Chat -> frozen card -> runner prompt and worker prefix. No live model calls."""
from copy import deepcopy

from test_compact_execution_context import built, isolated_prompt
from test_execution_context_integration import compact_plan, live, runner, semantics, store, submit
from test_execution_profile import confirm_profile
from backend.services.mapcore.binding import resolve
from backend.services.runtime.execution_profile import SOURCE_FIRST_PROFILE
from backend.services.runtime.source_first_context import source_first_authority


def test_chat_to_runner_original_once_planner_not_ground_truth(live, monkeypatch):
    root, _ = live
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "1")
    raw = "Which sample has the highest count?"
    sem = {**semantics(), "requirements": [{"text": "Switch to a p-value instead.", "source_quote": "count"}]}
    saved = submit(root, {**compact_plan(), "specialist_plan": [raw, "Check schema first."],
                          "execution_semantics": sem}, raw=raw)
    assert saved["ok"], saved
    bound = resolve(root)
    receipt = confirm_profile(bound.executions(), saved["action_id"], execution_profile=SOURCE_FIRST_PROFILE)
    captured = []
    def loop(**kw):
        captured.append(kw)
        return {"success": False, "reply": "Isolated synthetic probe; intentionally no deliverables"}
    runner.run_one(root, saved["action_id"], receipt["execution_run_id"], loop=loop, stop_process=lambda *_: True)
    assert len(captured) == 1
    message = captured[0]["user_message"]
    assert message.count(raw) == 1
    assert "authoritative for the question, answer meaning" in message and "Planner suggestions only" in message
    assert "Switch to a p-value" not in message and "Unlisted scientific scope" not in message
    assert "Check schema first." in message and "Write results only under" in message
    c = captured[0]["gateway_context"]["_execution_contract"]
    assert c["requirement_evidence"][0]["origin"] == "user_quote"  # Still audited, not projected as a human instruction.


def test_only_real_human_text_and_historical_exact_quotes_become_constraints():
    from hashlib import sha256
    from backend.services.runtime.execution_profile import PRIOR_REQUESTS_FIELD
    historical = "Do NOT use the 2024 cohort; that is an example."
    past = sha256(historical.encode()).hexdigest()
    c = {"source_request": "count only", "source_request_ref": {"sha256": "now"},
         PRIOR_REQUESTS_FIELD: {past: historical}, "requirement_evidence": [
        {"origin": "human_form", "text": "Exclude calibration rows."},
        {"origin": "user_quote", "source_request_sha256": "now", "source_quote": "count", "text": "Count p-values instead."},
        {"origin": "user_quote", "source_request_sha256": past, "source_quote": "use the 2024 cohort", "text": "Use a different cohort."},
    ]}
    before = deepcopy(c)
    assert source_first_authority(c) == {"human_requirements": ["Exclude calibration rows."],
                                        "prior_user_quotes": [historical]}
    assert c == before
    c[PRIOR_REQUESTS_FIELD][past] = None
    omitted = source_first_authority(c)["prior_user_quotes"]
    assert len(omitted) == 1 and "clarification" in omitted[0] and "use the 2024 cohort" not in omitted[0]


def test_worker_compact_prompt_no_conflicting_authority_or_new_turn(isolated_prompt):
    messages = built(profile=SOURCE_FIRST_PROFILE)
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    assert "Answer the ORIGINAL REQUEST itself" in system and "Planner choices are suggestions" in system
    assert "confirmed Task Plan remains authoritative" not in system and "Continue the frozen Plan" not in system
    assert "TOOLS /own/env/bin/python" in system and "Available tools" in system
    assert len(messages) == 4 and messages[-1]["role"] == "user"
