import json
from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator

from backend.services.shared.codex_tool_format import CodexToolFormat
from backend.services.shared.tool_call_protocol import ToolProtocolError


def tool(name='run_shell', **parameters):
    return {'type': 'function', 'function': {'name': name, 'parameters': parameters or {
        'type': 'object', 'properties': {'command': {'type': 'string'},
                                       'environment_effect': {'type': 'string', 'enum': ['none', 'changed']}},
        'required': ['command'], 'additionalProperties': False,
    }}}


@pytest.mark.parametrize('command', [
    'Rscript -e \'library(Seurat); x<-readRDS("outputs/T025/objects/epithelial.rds")\'',
    'python3 - <<\'PY\'\nprint({"a": "b", "quote": \'a"b\'})\nPY',
    'printf "%s\\n" "中文文件夹/图\\路径"',
])
def test_commands_are_single_encoded_object_fields_without_text_repair(command):
    fmt = CodexToolFormat([tool()])
    response = json.dumps({'action': {'tool': 'run_shell', 'arguments': {
        'command': command, 'environment_effect': None}}}, ensure_ascii=False)
    assert fmt.parse(response) == {'tool': 'run_shell', 'args': {'command': command}}


@pytest.mark.parametrize('action', [
    {'tool': 'run_shell', 'arguments': '{"command":"echo broken"}'},
    {'tool': 'not_advertised', 'arguments': {'command': 'x'}},
    {'tool': 'run_shell', 'arguments': {'command': 3, 'environment_effect': None}},
    {'tool': 'run_shell', 'arguments': {'command': 'x', 'environment_effect': 'invalid'}},
    {'tool': 'run_shell', 'arguments': {'command': 'x', 'environment_effect': None, 'unknown': True}},
])
def test_invalid_or_string_encoded_arguments_are_rejected_never_guessed(action):
    with pytest.raises(ToolProtocolError, match='action schema'):
        CodexToolFormat([tool()]).parse(json.dumps({'action': action}))


def test_optional_null_padding_does_not_change_explicit_nullable_values_or_defaults():
    spec = tool('inspect', type='object', properties={
        'path': {'type': 'string'}, 'nullable': {'type': ['string', 'null']},
        'mode': {'type': 'string', 'default': 'read'},
    }, required=['path'], additionalProperties=False)
    fmt = CodexToolFormat([spec])
    result = fmt.parse(json.dumps({'action': {'tool': 'inspect', 'arguments': {
        'path': 'a.csv', 'nullable': None, 'mode': None}}}))
    assert result['args'] == {'path': 'a.csv', 'nullable': None}
    assert spec['function']['parameters']['required'] == ['path']


def test_free_metadata_keeps_nested_objects_arrays_nulls_and_duplicate_detection():
    spec = tool('plan', type='object', properties={'metadata': {'type': 'object'}}, required=['metadata'])
    fmt = CodexToolFormat([spec])
    args = {'metadata': {'entries': [{'key': 'a', 'value': [1, None, {'entries': [{'key': 'b', 'value': True}]}]}]}}
    result = fmt.parse(json.dumps({'action': {'tool': 'plan', 'arguments': args}}))
    assert result['args'] == {'metadata': {'a': [1, None, {'b': True}]}}
    args['metadata']['entries'].append({'key': 'a', 'value': 2})
    with pytest.raises(ToolProtocolError, match='Duplicate key'):
        fmt.parse(json.dumps({'action': {'tool': 'plan', 'arguments': args}}))


def test_provider_unsupported_constraints_stay_enforced_at_host_boundary():
    fmt = CodexToolFormat([tool('inspect', type='object', properties={
        'paths': {'type': 'array', 'items': {'type': 'string'}, 'uniqueItems': True},
    }, required=['paths'], additionalProperties=False)])
    assert 'uniqueItems' not in json.dumps(fmt.schema)
    with pytest.raises(ToolProtocolError, match='uniqueItems'):
        fmt.parse(json.dumps({'action': {'tool': 'inspect', 'arguments': {'paths': ['a', 'a']}}}))


def test_full_chat_and_task_agent_catalogs_produce_closed_strict_schemas_without_mutation():
    from backend.routes.worker_routes import _worker_chat_control_tools
    from backend.services.biolab.worker.worker_agent_loop_service import _native_tool_specs
    for tools in [_worker_chat_control_tools(), _native_tool_specs(include_task_completion=True)]:
        original = deepcopy(tools)
        fmt = CodexToolFormat(tools)
        Draft202012Validator.check_schema(fmt.schema)
        assert tools == original
        def check(schema):
            if isinstance(schema, dict):
                if schema.get('type') == 'object':
                    assert schema['additionalProperties'] is False
                    assert set(schema.get('required', [])) == set(schema.get('properties', {}))
                for v in schema.values(): check(v)
            elif isinstance(schema, list):
                for v in schema: check(v)
        check(fmt.schema)
        assert fmt.parse('{"action":{"tool":"__final__","answer":"done"}}') == {'final': 'done'}
