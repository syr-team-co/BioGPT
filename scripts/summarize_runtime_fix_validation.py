"""Collect already-run checks. Does not run models, mutate projects or deploy."""
import argparse
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None


def junit(path):
    if not path.is_file():
        return None
    cases = list(ET.parse(path).getroot().iter('testcase'))
    failed = [item.attrib for item in cases if item.find('failure') is not None or item.find('error') is not None]
    skipped = sum(item.find('skipped') is not None for item in cases)
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'tests': len(cases), 'passed': len(cases) - skipped - len(failed),
            'skipped': skipped, 'failed': failed}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    stage = Path(__file__).resolve().parents[1]
    smoke = stage / 'performance_TEST/runtime_fix_smoke_20261116'
    package = stage / 'performance_TEST/runtime_fix_20261116'
    report = {
        'deployment': 'isolated_staging_only_live_services_not_restarted',
        'stage_root': str(stage),
        'checks': [entry for entry in (
            junit(stage / 'runtime_fix_regression.xml'),
            junit(stage / 'runtime_fix_final_regression.xml'),
            junit(package / 'sandbox_base.junit.xml'),
            junit(package / 'sandbox_warm.junit.xml'),
        ) if entry],
        'check_counts_note': 'Suites overlap. Do not add these pass counts as unique tests.',
        'cache_transport_smoke': {},
        'analysis_smoke': {},
        'posthoc_scoring': read_json(smoke / 'scoring.json'),
        'analysis_metrics': read_json(smoke / 'analysis_metrics.json'),
        'container_cleanup': read_json(smoke / 'container_cleanup.json'),
        'limitations': [
            'One paired execution-loop smoke, not a full product or scientific-accuracy benchmark.',
            'Concurrent host workload and stochastic generation prevent causal latency estimates.',
            'Cache hits are observed, not guaranteed for every request.',
            'Package tests use local/offline packages; they do not establish external mirror availability.',
            'Existing results were neither rewritten nor regraded. No production deployment occurred.',
        ],
    }
    for name in ('cache_fixed_1', 'cache_fixed_session_header'):
        path = smoke / name / 'result.json'
        report['cache_transport_smoke'][name] = {'path': str(path), 'result': read_json(path)}
    for variant in ('baseline', 'fixed'):
        root = smoke / ('q20q3_' + variant)
        result = read_json(root / 'result.json')
        report['analysis_smoke'][variant] = {
            'path': str(root), 'identity': read_json(root / 'identity.json'),
            'source_hashes_supplement': read_json(root / 'source_hashes_supplement.json'),
            'status': result.get('status') if result else 'not_finished',
            'execution_seconds': result.get('execution_seconds') if result else None,
            'total_seconds': result.get('seconds') if result else None,
            'tool_count': result.get('tool_count') if result else None,
            'acceptance': result.get('acceptance') if result else None,
            'inputs_unchanged': result.get('inputs_unchanged') if result else None,
        }
    tested = (report['analysis_smoke']['fixed'].get('identity') or {}).get('source_hashes') or {}
    differences = []
    for name, tested_hash in tested.items():
        path = stage / name
        final_hash = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        if tested_hash != final_hash:
            differences.append({'path': name, 'smoke_sha256': tested_hash, 'final_sha256': final_hash})
    report['post_smoke_source_changes'] = differences
    report['post_smoke_note'] = (
        'After the completed model smoke, the write_and_run wrapped Docker-transport-error '
        'guard was hardened. Normal-path analysis logic was not changed. See the final '
        'regression XML; the full live model smoke was not rerun after this exception-path change.'
        if differences else 'No production source changes after the fixed model smoke.')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'report': str(args.output), 'checks': len(report['checks']),
                      'smoke_statuses': {k: v['status'] for k, v in report['analysis_smoke'].items()}}))


if __name__ == '__main__':
    main()
