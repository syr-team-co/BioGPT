#!/usr/bin/env python3
"""Subprocess Docker double; never contacts a daemon or project services."""
import json
import os
from pathlib import Path
import subprocess
import sys

args = sys.argv[1:]
with open(os.environ['DEPLOY_TEST_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\n')
if args[:2] == ['compose', 'up'] and '--help' in args:
    print('--wait --wait-timeout')
elif args[:2] in (['compose', 'version'], ['info']):
    print('fixture Docker/Compose')
elif args and args[0] == 'run' and 'scripts/deployment_bootstrap.py' in args:
    start = args.index('scripts/deployment_bootstrap.py')
    raise SystemExit(subprocess.call([sys.executable, *args[start:]], cwd=os.getcwd()))
elif 'compose' in args:
    if 'ps' in args:
        if os.environ.get('DEPLOY_TEST_PS_FAIL') == '1':
            raise SystemExit(1)
        if os.environ.get('DEPLOY_TEST_RUNNING') == '1':
            print('fixture-container')
    elif 'config' in args:
        print(json.dumps({'services': {'backend': {'image':'fixture-app:local', 'environment':{
            'BIOLAB_WORKER_BASE_IMAGE':'fixture-worker:local'}}, 'frontend':{'image':'fixture-web:local'}}}))
    elif 'idle' in args and os.environ.get('DEPLOY_TEST_BUSY') == '1':
        raise SystemExit(1)
    elif 'initialize' in args and os.environ.get('DEPLOY_TEST_INIT_FAIL') == '1':
        raise SystemExit(1)
    elif 'up' in args and 'frontend' in args and os.environ.get('DEPLOY_TEST_HEALTH_FAIL') == '1':
        raise SystemExit(1)
    elif 'port' in args:
        print('0.0.0.0:3000')
elif args[:2] == ['image', 'inspect']:
    raise SystemExit(1 if os.environ.get('DEPLOY_TEST_MISSING_IMAGES') == '1' else 0)
