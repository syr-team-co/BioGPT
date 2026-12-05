"""Bounded protocol diagnostics without model text, tool arguments or secrets."""

import hashlib


def inspect_envelope(content):
    from backend.services.shared.tool_call_protocol import diagnostic
    return diagnostic(content)


def save(project, scope, diagnostic):
    from backend.services.mapcore.binding import resolve
    from backend.services.session.mapcore_session_store import SessionStore
    from backend.services.files import task_bundle_service as bundles
    from .specialist_chat_progress_service import _store
    # Separate from latest_progress: failed zero-tool turns must not erase
    # receipts needed to recover an earlier successful write.
    key = 'diagnostic_' + hashlib.sha256(str(diagnostic.get('chat_run_id') or diagnostic).encode()).hexdigest()[:32]
    bound = resolve(project)
    if bound:
        SessionStore(bound).write_many(scope, {key: diagnostic, 'latest_diagnostic': diagnostic})
    else:
        root = _store(project, scope)
        bundles.write_json(root / (key + '.json'), diagnostic)
        bundles.write_json(root / 'latest_diagnostic.json', diagnostic)
