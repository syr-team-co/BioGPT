"""Codex-only strict output schema -> BioGPT's provider-neutral tool envelope.

Commands/code are ordinary JSON string fields inside a structured argument
object, never a second JSON document encoded as a string. Native execution is
not enabled; the existing host validators and tool dispatcher remain authority.
"""
from copy import deepcopy

from jsonschema import Draft202012Validator

from .tool_call_protocol import ToolProtocolError, decode_object, validate_call

FORMAT_VERSION = 'codex-structured-tools-v2'
INSTRUCTIONS = (
    'Your FINAL response must follow the supplied schema: {"action":{...}}. '
    'For a tool, action.tool is its advertised name and action.arguments is a JSON OBJECT, '
    'not a JSON-encoded string. Put command/code text directly in its string field; '
    'do not double-encode arguments. Use null for unused optional fields. '
    'Open-ended metadata objects use {"entries":[{"key":"...","value":...}]} on this wire only. '
    'When done, return {"action":{"tool":"__final__","answer":"..."}}. '
    'Each operation request is a FINAL response for this turn; BioGPT executes it later. '
    'Do not invoke native tools or wait for a native tool result.'
)


def _object(properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}


def _open_object(schema):
    return schema.get('type') == 'object' and (
        'properties' not in schema and schema.get('additionalProperties') is not False
        or schema.get('additionalProperties') is True
    )


def _strict(schema):
    if not schema:
        return {'$ref': '#/$defs/biogpt_json_value'}
    result = deepcopy(schema)
    if '$ref' in result:
        raise ValueError('Codex tool parameter references must be resolved before transport')
    if _open_object(result):
        return {'$ref': '#/$defs/biogpt_json_object'}
    # The provider's constrained decoder supports a JSON Schema subset.
    # These constraints remain enforced by validate_call against the ORIGINAL
    # catalog before dispatch, rather than being sent as unsupported keywords.
    for keyword in ('uniqueItems', 'allOf', 'not', 'dependentRequired',
                    'dependentSchemas', 'if', 'then', 'else'):
        result.pop(keyword, None)
    if result.get('type') == 'object':
        required = set(result.get('required', []))
        properties = {}
        for name, value in result.get('properties', {}).items():
            child = _strict(value)
            properties[name] = child if name in required else {'anyOf': [child, {'type': 'null'}]}
        result.update(_object(properties))
    if result.get('type') == 'array':
        result['items'] = _strict(result.get('items', {}))
    for key in ('anyOf', 'oneOf'):
        if key in result:
            result['anyOf'] = [_strict(item) for item in result.pop(key)]
    # Defaults are host semantics, not values a strict decoder should invent.
    result.pop('default', None)
    return result


_JSON_DEFS = {
    'biogpt_json_object': _object({'entries': {'type': 'array', 'items': _object({
        'key': {'type': 'string'}, 'value': {'$ref': '#/$defs/biogpt_json_value'},
    })}}),
    'biogpt_json_value': {'anyOf': [
        {'type': 'string'}, {'type': 'number'}, {'type': 'boolean'}, {'type': 'null'},
        {'type': 'array', 'items': {'$ref': '#/$defs/biogpt_json_value'}},
        {'$ref': '#/$defs/biogpt_json_object'},
    ]},
}


def _json_value(value):
    if isinstance(value, list):
        return [_json_value(v) for v in value]
    if isinstance(value, dict):
        result = {}
        for entry in value['entries']:
            if entry['key'] in result:
                raise ToolProtocolError('Duplicate key in Codex metadata object')
            result[entry['key']] = _json_value(entry['value'])
        return result
    return value


def _host_value(schema, value):
    if _open_object(schema) or not schema:
        return _json_value(value)
    if schema.get('type') == 'object' and isinstance(value, dict):
        properties, required = schema.get('properties', {}), set(schema.get('required', []))
        return {name: _host_value(properties[name], item) for name, item in value.items()
                if item is not None or name in required or Draft202012Validator(properties[name]).is_valid(None)}
    if schema.get('type') == 'array' and isinstance(value, list):
        return [_host_value(schema.get('items', {}), item) for item in value]
    for child in schema.get('anyOf', schema.get('oneOf', [])):
        wire = {**_strict(child), '$defs': _JSON_DEFS}
        if Draft202012Validator(wire).is_valid(value):
            return _host_value(child, value)
    return value


class CodexToolFormat:
    def __init__(self, tools):
        self.tools = tools
        self.parameters = {t['function']['name']: t['function']['parameters'] for t in tools}
        branches = [_object({'tool': {'type': 'string', 'enum': [name]}, 'arguments': _strict(params)})
                    for name, params in self.parameters.items()]
        branches.append(_object({'tool': {'type': 'string', 'enum': ['__final__']}, 'answer': {'type': 'string'}}))
        self.schema = _object({'action': {'anyOf': branches}})
        # Attach recursion definitions only if an advertised field needs them.
        def references(node):
            if isinstance(node, dict):
                return '$ref' in node or any(references(v) for v in node.values())
            return isinstance(node, list) and any(references(v) for v in node)
        if references(self.schema):
            self.schema['$defs'] = deepcopy(_JSON_DEFS)
        self.validator = Draft202012Validator(self.schema)

    def parse(self, text):
        raw = decode_object(text)
        error = next(self.validator.iter_errors(raw), None)
        if error:
            # Never echo command text, user data or credential-bearing values.
            raise ToolProtocolError('Invalid Codex tool response: follow the advertised action schema; '
                                    'action.arguments must be an object with the selected tool parameters')
        action = raw['action']
        if action['tool'] == '__final__':
            return {'final': action['answer']}
        args = _host_value(self.parameters[action['tool']], action['arguments'])
        validate_call(action['tool'], args, self.tools)
        return {'tool': action['tool'], 'args': args}


def repair_message(reason):
    return {'role': 'developer', 'content': (
        'Correct the tool response for the SAME request. No operation from the rejected response was executed. '
        'Keep the real completed tool receipts; do not repeat completed operations. '
        'Return only the advertised Codex action object, with arguments as an object, never JSON inside a string. '
        'Error: ' + str(reason)[:1000]
    )}
