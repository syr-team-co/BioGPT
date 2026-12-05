"""Read-only recovery evidence from trusted execution receipts; no model call."""
from __future__ import annotations

import json
from pathlib import PurePosixPath


def _clip(value, limit=700):
    text = str(value or '')
    return text if len(text) <= limit else text[:limit] + '… [truncated; read the saved receipt for details]'


def _call(call: dict, run_id: str, *, detailed=False) -> dict:
    row = {key: call.get(key) for key in ('call_id', 'sequence', 'tool', 'status', 'exit_code')}
    row.update(execution_run_id=run_id, decision_summary=_clip(call.get('decision_summary'), 260))
    if detailed:
        # Clip fields, never slice a serialized JSON object in half.
        row['args'] = {str(key): _clip(value, 900) for key, value in list((call.get('args') or {}).items())[:6]}
        row['result_excerpt'] = _clip(call.get('result'), 1600)
    return row


def resume_progress(project_path: str, action: dict, previous: dict) -> dict:
    from backend.services.files import task_bundle_service as bundles

    sources, warnings, seen = [], [], {action.get('execution_run_id')}
    cursor = previous
    while cursor:
        run_id = cursor.get('execution_run_id')
        if run_id in seen or len(sources) >= 32 or cursor.get('action_id') != action.get('action_id'):
            warnings.append('Continuation ancestry stopped at a cycle, limit, or foreign task; inspect saved receipts.')
            break
        seen.add(run_id)
        sources.insert(0, cursor)
        if cursor.get('execution_intent') != 'resume':
            break  # Never mix the earlier completed edition into this unfinished edition.
        source_id = cursor.get('base_execution_run_id') or cursor.get('resume_from_execution_run_id')
        if not source_id:
            break
        try:
            cursor = bundles.history(project_path, action['action_id'], source_id)
        except ValueError:
            warnings.append(f'Historical receipt unavailable: {source_id}; do not assume its effects.')
            break

    ledger = [(row, call) for row in sources for call in (row.get('tool_calls') or []) if isinstance(call, dict)]
    recent = ledger[-3:]
    digest = previous.get('result_digest') or {}
    reason = digest.get('termination_reason') or previous.get('termination_reason') or 'unknown'
    summary = str(previous.get('summary') or '')
    if reason == 'unknown' and ('已达到本轮最大步数' in summary or 'Reached the step limit' in summary):
        reason = 'step_limit'  # Backward compatibility with platform-generated old summaries.

    # Stat only recorded/expected paths. Do not rescan the project or read large artifacts.
    expected = [str(path) for path in previous.get('expected_outputs') or []]
    recorded = [item.get('path') if isinstance(item, dict) else str(item) for item in previous.get('output_files') or []]
    paths = list(dict.fromkeys(path for path in expected + recorded if path))
    outputs = []
    for path in paths[:60]:
        row = {'path': path, 'expected': path in expected,
               'platform_metadata': PurePosixPath(path).name in {'manifest.json', 'run.json', 'contract.json', 'task_card.json', 'events.jsonl'}}
        try:
            target = bundles.safe_path(project_path, path)
            row.update(exists=target.exists(), size_bytes=target.stat().st_size if target.is_file() else None)
        except (OSError, ValueError):
            row.update(exists=None, note='Path unavailable or unsafe; inspect without assuming completion.')
        outputs.append(row)

    pack = {
        'kind': 'resume_progress', 'source_execution_run_id': previous.get('execution_run_id'),
        'source_output_dir': previous.get('output_dir'), 'stop_reason': reason,
        'prior_summary': _clip(summary, 1200),
        'source_receipts': [{'execution_run_id': row.get('execution_run_id'), 'output_dir': row.get('output_dir'),
                             'receipt_path': str(row.get('output_dir') or '') + '/run.json'} for row in sources],
        'tool_count': len(ledger),
        'successful_tool_count': sum(call.get('status') == 'completed' and call.get('exit_code') == 0 for _, call in ledger),
        'tool_ledger': [_call(call, row['execution_run_id']) for row, call in ledger[-48:]],
        'recent_tool_results': [_call(call, row['execution_run_id'], detailed=True) for row, call in recent],
        'last_recorded_tool': _call(ledger[-1][1], ledger[-1][0]['execution_run_id'], detailed=True) if ledger else None,
        'outputs': outputs, 'output_paths_omitted': max(0, len(paths) - len(outputs)),
        'remaining_completion_criteria': [_clip(item, 600) for item in (action.get('completion_criteria') or [])[:20]],
        'criteria_status': 'Not automatically verified. Tool success/file existence alone does not satisfy a criterion.',
        'next_step': 'Inspect the last recorded results and any unknown-effect call. Reuse successful work; finish only missing/invalid outputs or remaining validation and the final answer.',
        'warnings': warnings,
    }
    # Deterministic budget: retain the latest evidence and advertise omitted history.
    while len(json.dumps(pack, ensure_ascii=False)) > 24000 and pack['tool_ledger']:
        pack['tool_ledger'].pop(0)
    while len(json.dumps(pack, ensure_ascii=False)) > 24000 and pack['outputs']:
        pack['outputs'].pop()
        pack['output_paths_omitted'] += 1
    while len(json.dumps(pack, ensure_ascii=False)) > 24000 and pack['recent_tool_results']:
        pack['recent_tool_results'].pop(0)
    while len(json.dumps(pack, ensure_ascii=False)) > 24000 and len(pack['source_receipts']) > 1:
        pack['source_receipts'].pop(0)
    pack['source_receipts_omitted'] = len(sources) - len(pack['source_receipts'])
    pack['tool_ledger_omitted'] = len(ledger) - len(pack['tool_ledger'])
    return pack


RESUME_INSTRUCTIONS = (
    '\nRESUME the unfinished task, NOT rerun it from the beginning. The trusted progress above '
    'contains historical Tool Results; you may cite them as prior execution, never as calls made this turn. '
    'A step_limit/model_request_failed means the loop stopped, NOT that successful computation must be repeated. '
    'Check the last recorded tool and remaining criteria first. If analysis already produced valid outputs and '
    'only validation/final explanation remains, finish that validation and explanation; do NOT execute the whole '
    'analysis/plotting script again just because a new run directory was allocated. Targeted list_dir/read_file '
    'checks are allowed, not a reason to restart all discovery. Treat running/unknown-effect calls as uncertain '
    'and inspect their actual effects before any retry. Failed intermediate calls may have been repaired later. '
    'Keep prior run folders read-only. Reuse/copy only required valid artifacts to the current output paths '
    'without recomputation, repair report references if necessary, and generate only missing/invalid outputs. '
    'Do not copy platform metadata or recursively copy the task root (it contains runs/revisions). '
    'Verify the resulting deliverable and state what was reused, what was newly done, and what is still missing.'
)
