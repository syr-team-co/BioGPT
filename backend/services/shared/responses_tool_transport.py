"""Preserve Responses item boundaries. Never execute provisional stream deltas."""
from __future__ import annotations

from dataclasses import dataclass
import json
from types import SimpleNamespace

from .tool_call_protocol import ToolProtocolError


def response_structure(obj):
    """Safe diagnostics only: never persist message bodies, arguments or reasoning."""
    items = obj.get('output')
    return {'status': obj.get('status'), 'items': [
        {'type': i.get('type'), 'phase': i.get('phase'), 'status': i.get('status'),
         'content_parts': len(i['content']) if isinstance(i.get('content'), list) else 0}
        for i in (items if isinstance(items, list) else [])[:100] if isinstance(i, dict)]}


class ResponseNeedsContinuation(ToolProtocolError):
    """A completed response with no actionable result, not a provisional command."""

    def __init__(self, obj):
        super().__init__('Completed model response contained no final answer or function call')
        self.output = obj.get('output') or []  # In-memory continuation only.
        self.response_structure = response_structure(obj)


class ResponseContinuationExhausted(RuntimeError):
    """Do not multiply the continuation budget through generic protocol retries."""

    def __init__(self, diagnostics):
        count = len(diagnostics) - 1
        super().__init__(f'The model still returned no final answer or function call after {count} continuation requests')
        self.response_structure = diagnostics[-1]
        self.response_diagnostic = {'code': 'no_action_after_continuation',
                                    'continuation_count': count, 'responses': diagnostics}


@dataclass
class ParsedResponse:
    text: str
    response_id: str
    output: list
    tool_calls: list
    diagnostic: dict

    def __iter__(self):
        # Compatibility for read-only callers of the old (text, id) parser.
        return iter((self.text, self.response_id))


def parse_response(obj):
    if not isinstance(obj, dict):
        raise ToolProtocolError('Expected a response object')
    if obj.get('status') != 'completed':
        raise ToolProtocolError('Model response did not complete; no tool was executed')
    output = obj.get('output') or []
    if not isinstance(output, list) or any(not isinstance(item, dict) for item in output):
        raise ToolProtocolError('Invalid response output items')
    messages, calls, seen = [], [], set()
    for item in output:
        kind = item.get('type')
        if item.get('status', 'completed') != 'completed':
            raise ToolProtocolError('Incomplete response item; no tool was executed')
        if kind == 'function_call':
            call_id = item.get('call_id')
            if (not isinstance(call_id, str) or not call_id or call_id in seen
                    or not isinstance(item.get('name'), str) or not item['name']):
                raise ToolProtocolError('Missing or duplicate function call identity')
            seen.add(call_id)
            calls.append(SimpleNamespace(id=call_id, type='function', function=SimpleNamespace(
                name=item['name'], arguments=item.get('arguments', ''))))
        elif kind == 'message':
            content = item.get('content')
            if (not isinstance(content, list) or any(not isinstance(c, dict) for c in content)
                    or any(not isinstance(c.get('text', c.get('refusal', '')), str) for c in content)):
                raise ToolProtocolError('Invalid response message content')
            messages.append(item)
        elif kind != 'reasoning':
            raise ToolProtocolError('Unsupported response item type; no tool was executed')
    final = [m for m in messages if m.get('phase') == 'final_answer']
    # Commentary must never become a command. Older providers omit phase.
    selected = final or [m for m in messages if not m.get('phase')]
    if len(selected) > 1:
        raise ToolProtocolError('Multiple final response messages; no tool was executed')
    text = ''.join(c.get('text') or c.get('refusal') or '' for m in selected
                   for c in m.get('content', []) if c.get('type') in {'output_text', 'refusal'})
    if not text.strip() and not calls:
        if any(m.get('phase') not in {None, '', 'commentary', 'final_answer'} for m in messages):
            raise ToolProtocolError('Unsupported response message phase')
        raise ResponseNeedsContinuation(obj)
    return ParsedResponse(text.strip(), str(obj.get('id') or ''), output, calls, {
        'status': 'completed', 'items': [
            {'type': i.get('type'), 'phase': i.get('phase'),
             'content_parts': len(i.get('content') or [])} for i in output[:100]],
        'tool_calls': len(calls)})


def _stream_lines(response):
    # A dechunking proxy can leave a small completed SSE response below
    # requests.iter_lines' buffered chunk size while keeping the socket open.
    # read1 exposes available bytes without waiting for EOF or a full chunk.
    read = getattr(getattr(response, "raw", None), "read1", None)
    if not callable(read):
        yield from response.iter_lines(decode_unicode=True)
        return
    pending = b""
    while True:
        chunk = read(65536, decode_content=True)
        if not chunk:
            if pending:
                yield pending
            return
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            yield line
        if len(pending) > 4 * 1024 * 1024:
            raise ToolProtocolError("Unbounded model stream frame; no tool was executed")


def parse_stream(response, *, on_text_delta=None, cancel_event=None, budget=None):
    # Only response.completed is authoritative. Item/delta events may be replayed,
    # interleaved or end mid-argument; none authorizes a tool operation.
    final = None
    if budget is not None:
        from .model_request_budget import SSEProgress
        progress = SSEProgress(budget)
    for raw in _stream_lines(response):
        if budget is not None:
            budget.check()
        if cancel_event is not None and cancel_event.is_set():
            response.close()
            raise InterruptedError('Chat completion was aborted')
        line = raw.decode('utf-8', errors='replace') if isinstance(raw, bytes) else str(raw or '')
        line = line.strip()
        if line.startswith('data:'):
            line = line[5:].strip()
        if not line or line == '[DONE]':
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if budget is not None:
            progress.feed(b"data: " + line.encode("utf-8") + b"\n\n")
        if event.get('type') in {'error', 'response.failed', 'response.incomplete'}:
            raise ToolProtocolError('Model response failed or was incomplete; no tool was executed')
        if event.get('type') == 'response.completed':
            if final is not None and final != event.get('response'):
                raise ToolProtocolError('Conflicting completed responses')
            final = event.get('response')
            # response.completed is authoritative; do not wait for socket EOF.
            # Proxies may keep an SSE connection alive with heartbeats forever.
            break
    if not isinstance(final, dict):
        raise ToolProtocolError('Model stream ended before response.completed; no tool was executed')
    try:
        parsed = parse_response(final)
    except ToolProtocolError as exc:
        exc.response_structure = response_structure(final)
        raise
    # Do not expose provisional commentary/JSON through the user-facing callback.
    if parsed.text and callable(on_text_delta):
        on_text_delta(parsed.text, parsed.text)
    return parsed
