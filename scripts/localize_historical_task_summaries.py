"""Inventory/install reviewed English task-summary display text, without LLM calls.

Usage: python -m scripts.localize_historical_task_summaries inventory --root files --output inventory.json
       python -m scripts.localize_historical_task_summaries install --root files --translations translations.json
Translations are local project data; do not commit them or user summaries to Git.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import uuid

from backend.services.files.task_summary_language_service import (
    catalog_path, text_id, transform_summaries,
)

HAN = re.compile(r'[\u3400-\u9fff]')
PATTERNS = (
    'plan.json', 'state/state.json', 'observer/tasks.json', 'observer/state.json',
    'sessions/execution/*/session.json', 'sessions/execution/*/steps.json',
    'execution_sessions/*/session.json', 'execution_sessions/*/steps.json',
    'task_bundles/*/state.json', 'task_bundles/*/runs/*.json', 'tasks/*/latest_result.json',
)


def inventory(root: Path) -> dict:
    entries = {}
    for control in sorted(root.glob('*/.biolab')):
        if control.is_symlink() or control.parent.is_symlink():
            continue
        for pattern in PATTERNS:
            for path in sorted(control.glob(pattern)):
                if any(p.is_symlink() for p in (path, *path.parents)):
                    continue
                try:
                    payload = json.loads(path.read_text(encoding='utf-8'))
                except (ValueError, OSError):
                    continue

                def collect(source):
                    if HAN.search(source):
                        row = entries.setdefault(text_id(source), {
                            'id': text_id(source), 'source': source, 'english': '', 'projects': [],
                        })
                        if control.parent.name not in row['projects']:
                            row['projects'].append(control.parent.name)
                    return source

                transform_summaries(payload, collect)
    return {'schema_version': 1, 'language': 'en', 'entries': list(entries.values())}


def install(root: Path, translations: dict) -> dict:
    current = inventory(root)
    reviewed = {row['id']: row for row in translations['entries']}
    projects = {}
    # Validate the complete inventory before publishing any catalog.
    for row in current['entries']:
        candidate = reviewed.get(row['id'], {})
        english = candidate.get('english', '')
        if candidate.get('source') != row['source'] or not english.strip():
            raise ValueError(f"Missing reviewed translation: {row['id']}")
        # Inline paths/identifiers and numeric values must survive verbatim.
        for token in re.findall(r'`[^`]+`', row['source']):
            if token not in english:
                raise ValueError(f"Changed inline identifier {token} in {row['id']}")
        original_numbers = set(re.findall(r'\d+(?:[.,]\d+)*', row['source']))
        translated_numbers = set(re.findall(r'\d+(?:[.,]\d+)*', english))
        if original_numbers != translated_numbers:
            raise ValueError(f"Changed numeric values in {row['id']}: {original_numbers ^ translated_numbers}")
        prose = re.sub(r'`[^`]+`', '', english)
        for term in candidate.get('preserved_terms', []):
            if not isinstance(term, str) or not term or term not in row['source']:
                raise ValueError(f"Invalid preserved name in {row['id']}")
            prose = prose.replace(term, '')
        if HAN.search(prose):
            raise ValueError(f"Untranslated prose in {row['id']}")
        for project in row['projects']:
            projects.setdefault(project, []).append({
                'id': row['id'], 'source': row['source'], 'english': english,
                'preserved_terms': candidate.get('preserved_terms', []),
            })
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    counts = {}
    for project, entries in projects.items():
        target = catalog_path(str(root / project))
        if target is None:
            raise ValueError(f'Unsafe catalog path for {project}')
        target.parent.mkdir(parents=True, exist_ok=True)
        # Backup contains the original text and exact reviewed display mapping;
        # source records themselves are never rewritten.
        backup = target.parent / 'backups' / stamp
        backup.mkdir(parents=True, exist_ok=False)
        if target.exists():
            shutil.copy2(target, backup / 'previous_catalog.json')
        payload = {'schema_version': 1, 'language': 'en', 'created_at': stamp,
                   'source_records_unchanged': True, 'entries': entries}
        content = json.dumps(payload, ensure_ascii=False, indent=2) + '\n'
        (backup / 'reviewed_catalog.json').write_text(content, encoding='utf-8')
        temporary = target.with_name(f'.{target.name}.{uuid.uuid4().hex}.tmp')
        temporary.write_text(content, encoding='utf-8')
        temporary.replace(target)
        counts[project] = len(entries)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['inventory', 'install'])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--translations', type=Path)
    args = parser.parse_args()
    if args.command == 'inventory':
        data = inventory(args.root.resolve())
        content = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
        if args.output:
            args.output.write_text(content, encoding='utf-8')
        else:
            print(content)
    else:
        print(json.dumps(install(args.root.resolve(), json.loads(args.translations.read_text(encoding='utf-8')))))


if __name__ == '__main__':
    main()
