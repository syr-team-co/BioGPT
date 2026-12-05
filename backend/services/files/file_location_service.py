"""Mutable locations, immutable provenance. This is an index, not task state."""
from __future__ import annotations

import hashlib
from pathlib import Path

from backend.services.files import task_bundle_service as bundles


def _file(project):
    return bundles.safe_path(project, '.biolab/session_engine/project_file_ops/locations.json', internal=True)


def records(project):
    return bundles.read_json(_file(project)).get('artifacts', {})


def identify(project, path, *, refs=None):
    for row in records(project).values():
        if row.get('path') == path and row.get('availability') != 'trashed':
            return dict(row)
    refs = bundles.artifact_refs(project) if refs is None else refs
    exact = [r for r in refs if r.get('path') == path]
    ref = exact[-1] if exact else {}
    if not ref:
        parents = [r for r in refs if r.get('path') and path.startswith(r['path'].rstrip('/') + '/')]
        if parents:
            parent = max(parents, key=lambda r: len(r['path']))
            ref = {k: parent[k] for k in ('producer_action_id', 'producer_execution_run_id', 'producer_status') if k in parent}
        else:
            owners = [s for s in bundles.states(project) if not s.get('deleted') and path.startswith(s['root_dir'] + '/')]
            if owners:
                owner = max(owners, key=lambda s: len(s['root_dir']))
                ref = {'producer_action_id': owner['action_id'], 'producer_status': owner.get('latest_status')}
    identity = ref.get('artifact_id') or 'art_' + hashlib.sha256(
        f"{Path(project).resolve()}|{ref.get('producer_action_id')}|{ref.get('producer_execution_run_id')}|{path}".encode()).hexdigest()[:24]
    return {**ref, 'artifact_id': identity, 'path': path, 'original_path': path, 'aliases': [path], 'availability': 'available'}


def relocate(project, identity, destination, operation_id, sha256, *, trashed=False):
    with bundles.transaction(project):
        rows = records(project)
        previous = rows.get(identity['artifact_id'], identity)
        if previous.get('last_operation_id') == operation_id and previous.get('path') == destination:
            return
        rows[identity['artifact_id']] = {**identity, **previous,
            'aliases': list(dict.fromkeys([*(previous.get('aliases') or []), previous['path'], destination])),
            'path': destination, 'availability': 'trashed' if trashed else 'available',
            'location_revision': int(previous.get('location_revision', 0)) + 1,
            'last_operation_id': operation_id, 'sha256': sha256}
        bundles.write_json(_file(project), {'version': 1, 'artifacts': rows})


def locate(project, path, *, artifact_id=None, index=None):
    rows = records(project) if index is None else index
    if artifact_id and artifact_id in rows:
        return rows[artifact_id]
    matches = [r for r in rows.values() if path in (r.get('aliases') or []) or r['path'] == path]
    if len(matches) != 1:
        return None
    row = matches[0]
    if row['path'] != path and (Path(project) / path).exists():
        return None  # A newly created file at an old path is not the moved artifact.
    return row


def overlay(project, by_path, by_id):
    for row in records(project).values():
        identity = row['artifact_id']
        updated = {**by_id.get(identity, {}), **row}
        by_id[identity] = updated
        for alias in row.get('aliases') or []:
            # Never misattribute a new file occupying an old path.
            if alias == row['path'] or not (Path(project) / alias).exists():
                by_path[alias] = updated
        if row['availability'] != 'trashed':
            by_path[row['path']] = updated


def view_paths(project, paths):
    index = records(project)
    result = []
    for value in paths or []:
        path = value.get('path', '') if isinstance(value, dict) else str(value)
        relative = path.removeprefix('/workspace/project_data/')
        row = locate(project, relative, index=index)
        if row and row['availability'] == 'trashed':
            continue
        current = row['path'] if row else path
        result.append({**value, 'path': current} if isinstance(value, dict) else current)
    return result


def assert_bundle_not_reorganized(project, root):
    for row in records(project).values():
        if row.get('path') == row.get('original_path') and row.get('availability') == 'available':
            continue
        if any(p == root or p.startswith(root.rstrip('/') + '/') for p in [row['path'], *row.get('aliases', [])]):
            raise ValueError('This task has reorganized results. Use File change history / project_files to manage its files; task identity and historical receipts must remain intact.')


def assert_contract_locations(project, action):
    """Never silently rewrite a signed contract after moving/deleting its inputs."""
    from backend.services.files.file_change_service import assert_no_change_in_progress
    refs = action.get('input_refs') or []
    paths = [p.get('path') if isinstance(p, dict) else str(p) for p in action.get('inputs') or []]
    paths += [r.get('path') for r in refs if isinstance(r, dict)]
    paths = [p.removeprefix('/workspace/project_data/') for p in paths if p]
    assert_no_change_in_progress(project, [*paths, action.get('output_dir'), action.get('task_root_dir')])
    index = records(project)
    for path in paths:
        for row in index.values():
            if path == row['path'] and row.get('availability') == 'available':
                continue
            if any(path == alias or alias.startswith(path.rstrip('/') + '/') for alias in row.get('aliases') or []):
                raise ValueError('Task inputs/outputs have moved or were recycled. Refresh the plan with current file locations and confirm the new version; the frozen contract will not be silently rewritten.')
