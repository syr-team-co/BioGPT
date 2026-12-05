"""Deterministic resume/stdio fixture. Never calls a model or executes a tool."""

import json
import sys
import time
import uuid
from pathlib import Path

state_path = Path.cwd() / "fixture-thread.json"


def emit(value):
    print(json.dumps(value), flush=True)


for line in sys.stdin:
    frame = json.loads(line)
    method, params = frame.get("method"), frame.get("params") or {}
    if method == "initialized":
        continue
    if method == "initialize":
        result = {"userAgent": "fixture"}
    elif method == "thread/start":
        state = {"id": str(uuid.uuid4()), "model": params["model"], "inputs": [],
                 "instructions": params.get('baseInstructions', '')}
        state_path.write_text(json.dumps(state))
        result = {"thread": {"id": state["id"]}}
    elif method == "thread/resume":
        state = json.loads(state_path.read_text())
        assert params["threadId"] == state["id"]
        state['instructions'] = params.get('baseInstructions', '')
        state_path.write_text(json.dumps(state))
        result = {"thread": {"id": state["id"]}}
    elif method == "turn/start":
        state = json.loads(state_path.read_text())
        state["inputs"].append(params["input"])
        state_path.write_text(json.dumps(state))
        emit({"id": frame["id"], "result": {"turn": {"id": "turn"}}})
        if state["model"] == "fourth-stall" and len(state["inputs"]) >= 4:
            emit({"method":"item/agentMessage/delta", "params":{"delta":"partial response"}})
            for _ in range(300):
                time.sleep(.1)
                emit({"method":"thread/status/changed", "params":{"status":"active"}})
        if state["model"] == "wait":
            time.sleep(30)
        if state["model"] in {"progressing", "heartbeat-only"}:
            for _ in range(6):
                time.sleep(0.15)
                if state["model"] == "progressing":
                    emit({"method": "item/agentMessage/delta", "params": {"delta": "x"}})
                else:
                    emit({"method": "thread/status/changed", "params": {"status": "active"}})
        if state["model"] == "native-tool":
            emit({"method": "item/started", "params": {"item": {"type": "commandExecution"}}})
            time.sleep(30)
        if state["model"] in {"retry-success", "retry-failure", "retry-wait"}:
            emit({"method": "item/agentMessage/delta", "params": {"delta": "incomplete response"}})
            emit({"method": "error", "params": {"willRetry": True, "error": {"message": "Reconnecting... 1/5"}}})
            if state["model"] == "retry-failure":
                emit({"method": "error", "params": {"willRetry": False, "error": {"message": "stream exhausted"}}})
            if state["model"] == "retry-wait":
                time.sleep(30)
        latest = params["input"][0]["text"]
        answer = (
            '{"final":"done"}'
            if "TOOL_RESULT_OK" in latest
            else '{"tool":"read_file","args":{"path":"raw/input.csv"}}'
        )
        if params.get("outputSchema"):
            branches = params['outputSchema']['properties']['action']['anyOf']
            arguments = next(branch['properties']['arguments'] for branch in branches
                             if branch['properties']['tool']['enum'] == ['read_file'])
            answer = json.dumps({'action':
                {'tool': '__final__', 'answer': 'done'} if 'TOOL_RESULT_OK' in latest else
                {'tool': 'read_file', 'arguments': {
                    key: 'raw/input.csv' if key == 'path' else None
                    for key in arguments['properties']}}})
            state['last_output_schema'] = params['outputSchema']
            state_path.write_text(json.dumps(state))
            if (state['model'] == 'format-repair' and 'TOOL_RESULT_OK' not in latest
                    and 'Correct the tool response for the SAME request' not in state['instructions']):
                answer = '{"action":{"tool":"read_file","arguments":{"path":"bad"quote"}}}'
        emit(
            {
                "method": "item/completed",
                "params": {"item": {"type": "agentMessage", "text": answer}},
            }
        )
        emit({"method": "turn/completed", "params": {"turn": {"status": "completed"}}})
        continue
    else:
        raise AssertionError("unexpected method " + str(method))
    emit({"id": frame["id"], "result": result})
