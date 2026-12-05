"""Isolated latency probe. Never sends real tools to a Specialist/project runtime.

Pass --live-model to use the configured model with the recorded planning context.
All writes, including simulated receipts, stay in a newly created diagnostic dir.
"""
import argparse
import json
from pathlib import Path
import tempfile
import time

from backend.routes import worker_routes as routes
from backend.services.session import chat_plan_receipt_guard as guard
from backend.services.session.plan_submission_service import validate_submission


METRICS_PATH = None


def emit(**data):
    line = json.dumps(data, ensure_ascii=False)
    print(line, flush=True)
    if METRICS_PATH is not None:
        with METRICS_PATH.open('a', encoding='utf-8') as stream:
            stream.write(line + '\n')


def main():
    global METRICS_PATH
    parser = argparse.ArgumentParser()
    parser.add_argument('--live-model', action='store_true')
    parser.add_argument('--protocol-probe', action='store_true')
    args = parser.parse_args()
    if not args.live_model:
        raise SystemExit('Explicit --live-model required; no model calls made.')
    project = Path('/app/files/Bladder_scRNA')
    request_run = json.loads((project / '.biolab/session_engine/chat_runs/chr_fb3ad597277b46f1ab04fbeb7b121ec6.json').read_text())
    source = json.loads((project / '.biolab/session_engine/chat_tool_progress/0841eeaea981c70703fd10cfada1c2d2/ctp_f61e32a974f045089264fdcad58ac19a.json').read_text())
    prompt = (project / '.biolab/sessions/worker_chat/rendered_prompts/rw_3bd615600f.txt').read_text()
    recorded_reads = [r for r in source['receipts'] if r['tool'] == 'read_specialist_file']
    scratch = tempfile.mkdtemp(prefix='chat-latency-', dir='/app/tmp')
    METRICS_PATH = Path(scratch) / 'metrics.jsonl'
    route = routes.resolve_openai_route('worker')
    emit(event='start', provider=route['provider_type'], model=route['model'], prompt_chars=len(prompt), scratch=scratch)
    original_stream = routes._stream_worker_chat_completion_round
    timing = []

    def timed_stream(**kw):
        request = dict(kw['kwargs'])
        request.update(timeout=(10, 90), max_retries=1)
        kw['kwargs'] = request
        is_review = request['messages'][0].get('content') == guard.REVIEW_PROMPT
        started = time.perf_counter()
        emit(event='model_start', kind='review' if is_review else 'model')
        content, calls = original_stream(**kw)
        kind = 'review' if is_review else 'model'
        envelope = routes._parse_worker_chat_json_tool_envelope(content)
        operation = (envelope or {}).get('tool') or ('final' if (envelope or {}).get('final') else 'text')
        if calls:
            operation = ','.join(c['function']['name'] for c in calls)
        row = dict(event='model_call', kind=kind, operation=operation,
                   seconds=round(time.perf_counter() - started, 3), output_chars=len(content),
                   input_chars=sum(len(str(m.get('content') or '')) for m in request['messages']))
        if not envelope and not calls and not is_review:
            row['has_hidden_review'] = '<project_map_review>' in content
            row['starts_json'] = content.lstrip().startswith('{')
            try:
                raw = json.loads(content)
                row['json_shape'] = {k: type(v).__name__ for k, v in raw.items()} if isinstance(raw, dict) else type(raw).__name__
            except ValueError as exc:
                row['json_error'] = str(exc)
        timing.append(row)
        emit(**row)
        return content, calls

    def isolated_tool(**kw):
        name, tool_args = kw['tool_name'], kw['tool_args']
        started = time.perf_counter()
        if name == 'read_specialist_file':
            start = int(tool_args.get('start_line') or 1)
            matched = next((r for r in recorded_reads if r['args'].get('path') == tool_args.get('path')
                            and int(r['args'].get('start_line') or 1) == start), None)
            result = matched['result'] if matched else {'ok':False, 'status':'rejected', 'reason':'Read-only diagnostic: this read was not recorded.'}
        elif name == 'submit_plan':
            try:
                checked = validate_submission(tool_args)
                result = {'ok':True, 'plan_submission_result':True, 'status':'saved',
                    'action_id':'act_latency_simulated', 'task_no':'T-DIAG', 'title':checked['title'],
                    'action_status':'awaiting_confirmation', 'execution_started_by_submission':False,
                    'diagnostic_only':True, 'message':'Diagnostic simulation only; no real project task was created or executed.'}
            except ValueError as exc:
                result = {'ok':False, 'status':'rejected', 'reason':str(exc)}
        else:
            result = {'ok':False, 'status':'rejected', 'reason':'Diagnostic tool boundary: no real project operations are permitted.'}
        emit(event='simulated_tool', tool=name, seconds=round(time.perf_counter()-started, 3))
        return result

    routes._stream_worker_chat_completion_round = timed_stream
    routes._execute_worker_tool = isolated_tool
    routes.WORKER_CHAT_TOOL_MAX_ROUNDS = 6
    if args.protocol_probe:
        timed_stream(client=route['client'], cancel_event=None, chat_run_id='', kwargs={'model':route['model'], 'messages':[
            {'role':'system', 'content':routes._worker_chat_json_tool_protocol(routes._worker_chat_control_tools())},
            {'role':'system', 'content':prompt},
            {'role':'user', 'content':request_run['request_message_preview']} ]})
        return
    started = time.perf_counter()
    answer = routes._run_worker_chat_completion(client=route['client'], model_name=route['model'],
        provider_type=route['provider_type'], provider=route['provider'],
        messages=[{'role':'system','content':prompt}, {'role':'user','content':request_run['request_message_preview']}],
        user_message=request_run['request_message_preview'], current_folder=scratch,
        worker_type='diagnostic', worker_id=999999, worker_name='Diagnostic',
        specialist_instance_id='spi_latency_simulated', chat_run_id='chr_latency_simulated',
        gateway_context={}, on_partial=lambda _text: emit(event='first_visible_reply', seconds=round(time.perf_counter()-started, 3)))
    emit(event='loop_finished', seconds=round(time.perf_counter()-started, 3),
         model_calls=len(timing), review_calls=sum(r['kind']=='review' for r in timing), answer_chars=len(answer))

    # An isolated ordinary greeting quantifies the extra receipt check separately.
    started = time.perf_counter()
    result = routes._review_worker_chat_plan_outcome(client=route['client'], model_name=route['model'],
        messages=[{'role':'user','content':'hi'}], user_message='hi', candidate='你好，有什么需要我帮忙的？',
        state={'receipts':[]}, selected_task=None, cancel_event=None, chat_run_id='', register_cancel_callback=None)
    emit(event='greeting_receipt_review', next_step=result['next_step'], seconds=round(time.perf_counter()-started, 3))


if __name__ == '__main__':
    main()
