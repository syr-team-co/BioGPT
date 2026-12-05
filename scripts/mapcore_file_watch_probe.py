"""Temporary live-bridge probe; never operates on research projects.

Run prepare/status/cleanup inside backend. Between calls, edit the returned
FileWatchProbe_<uuid>/probe.txt on the Windows host to exercise that bridge.
"""
import argparse
import json
import shutil
import uuid
from pathlib import Path
from sqlalchemy import select, update, delete
from backend.services.mapcore import schema as db
from backend.services.mapcore.store import configured_store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare', 'status', 'cleanup'])
    parser.add_argument('--id', default='')
    args = parser.parse_args()
    key = args.id or ('filewatch_probe_' + uuid.uuid4().hex)
    if not key.startswith('filewatch_probe_') or len(key) != 48 or any(c not in '0123456789abcdef' for c in key[16:]):
        raise ValueError('Only an exact generated probe identity is accepted')
    base = Path('/app/files').resolve()
    root = base / ('FileWatchProbe_' + key[16:])
    assert root.parent == base and root != base
    store = configured_store()
    if args.command == 'prepare':
        root.mkdir(exist_ok=False)
        store.create_project(key, name='Temporary File Watch Probe', source_path=str(root))
        with store.engine.begin() as conn:
            conn.execute(update(db.projects).where(db.projects.c.project_id == key).values(authority='mapcore'))
        marker = root / '.biolab/mapcore/binding.json'
        marker.parent.mkdir(parents=True)
        marker.write_text(json.dumps({'schema': 'mapcore.binding.v1', 'authority': 'mapcore', 'project_id': key}))
        print(json.dumps({'id': key, 'root': str(root)}))
    else:
        project = store.project(key)
        if project['source_path'] != str(root):
            raise ValueError('Probe binding mismatch')
        if args.command == 'status':
            with store.read_snapshot() as conn:
                rows = conn.execute(select(db.entities.c.payload).where(db.entities.c.project_id == key,
                    db.entities.c.entity_type == 'file_operation')).scalars().all()
                entries = conn.execute(select(db.entities.c.payload).where(db.entities.c.project_id == key,
                    db.entities.c.entity_type == 'file_entry')).scalars().all()
            print(json.dumps({'operations': rows, 'entries': entries}))
        else:
            # Fence the probe before deleting only its own relational children.
            with store.engine.begin() as conn:
                conn.execute(update(db.projects).where(db.projects.c.project_id == key).values(authority='staged'))
            with store.engine.begin() as conn:
                for table in reversed(db.metadata.sorted_tables):
                    if 'project_id' in table.c:
                        conn.execute(delete(table).where(table.c.project_id == key))
            if root.exists():
                assert root.resolve() == root and root.name == 'FileWatchProbe_' + key[16:]
                shutil.rmtree(root)
            print('Removed only the generated File Watch probe and its test records.')


if __name__ == '__main__':
    main()
