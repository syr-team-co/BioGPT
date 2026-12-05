"""Deterministic stdio fixture; not a model, credentials or a real CLI."""
import json
import os
from pathlib import Path
import sys
import time

marker = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'fixture-signed-in'
args = sys.argv[1:]
if args[:2] == ['auth', 'status']:
    signed = marker.exists()
    print(json.dumps({'loggedIn': signed, 'authMethod': 'claude.ai' if signed else 'none',
        'subscriptionType': 'fixture', 'accessToken': 'never-expose-this-field'}))
    sys.exit(0 if signed else 1)
if args[:2] == ['auth', 'login']:
    print('https://claude.com/oauth/authorize?fixture=1', flush=True)
    print('Paste code here: ', end='', flush=True)
    code = sys.stdin.readline().strip()
    if code == 'AUTH-CODE-FIXTURE':
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        sys.exit(0)
    sys.exit(1)
if args[:2] == ['auth', 'logout']:
    marker.unlink(missing_ok=True)
    sys.exit(0)

line = json.loads(sys.stdin.readline())
def emit(frame):
    print(json.dumps(frame), flush=True)
if line['type'] == 'control_request':
    emit({'type':'control_response','response':{'request_id':line['request_id'],
        'subtype':'success','response':{'models':[{'value':'sonnet'}, {'value':'opus'}, {'value':'sonnet'}]}}})
    time.sleep(20)  # menu must terminate this idle process
    sys.exit(0)
model = args[args.index('--model') + 1]
emit({'type':'system','subtype':'init','tools':[]})


def respond(line):
    if model == 'wait' or 'WAIT_THIS_TURN' in json.dumps(line):
        time.sleep(20)
    if model == 'native-tool':
        emit({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Bash','input':{}}]}})
        time.sleep(20)
    if model == 'error':
        emit({'type':'result','subtype':'success','is_error':True,'result':'Not logged in'})
    elif model == 'truncated':
        sys.exit(1)
    elif model == 'chat-mixed-loop':
        system = Path(args[args.index('--system-prompt-file') + 1]).read_text()
        if 'MIXED_TOOL_EXECUTED_ONCE' in json.dumps(line):
            text = '{"final":"Checked inputs; no formal analysis started."}'
        elif 'Protocol repair for the SAME request' in system:
            text = '{"tool":"quick_exec","args":{"language":"shell","code":"pwd","timeout_seconds":30}}'
        else:
            text = 'Let me check the inputs first.\n\n{"tool":"quick_exec","args":{"language":"shell","code":"pwd","timeout_seconds":30}}'
        emit({'type':'stream_event','event':{'delta':{'type':'text_delta','text':text}}})
        emit({'type':'result','subtype':'success','is_error':False,'result':text})
    elif model == 'tool-loop':
        # Deliberately compact JSON: host reformatting must not force a new session.
        text = '{"final":"done"}' if 'TOOL_RESULT_OK' in json.dumps(line) else '{"tool":"read_file","args":{"path":"raw/input.csv"}}'
        emit({'type':'stream_event','event':{'delta':{'type':'text_delta','text':text}}})
        emit({'type':'result','subtype':'success','is_error':False,'result':text})
    else:
        emit({'type':'stream_event','event':{'delta':{'type':'text_delta','text':'PROBE_OK'}}})
        emit({'type':'result','subtype':'success','is_error':False,'result':'PROBE_OK'})


respond(line)
if '--no-session-persistence' not in args:
    for next_line in sys.stdin:
        respond(json.loads(next_line))
