"""Disposable browser QA: real Settings/library routes, synthetic model responses.

No real credentials, auth operations, provider inference or project access.
All settings are scoped to a TemporaryDirectory and removed on process exit.
"""
from pathlib import Path
import os
import sys
import tempfile
import signal

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main():
    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    with tempfile.TemporaryDirectory(prefix='biogpt-model-library-qa-') as directory:
        os.environ['SYRBIO_SETTINGS_PATH'] = directory + '/settings.json'
        os.environ['SYRBIO_SECRETS_PATH'] = directory + '/secrets.json'
        from flask import Flask, abort, request, send_from_directory
        from backend.routes.system_routes import system_bp
        from backend.services.shared import model_library_service as library
        from backend.services.shared import model_provider_probe as discovery
        from backend.services.shared import claude_code_service as claude
        from backend.services.shared import user_settings_service as settings
        for key in ('OPENAI_API_KEY', 'OPENROUTER_API_KEY', 'ANTHROPIC_API_KEY', 'DEEPSEEK_API_KEY', 'GEMINI_API_KEY'):
            os.environ.pop(key, None)
        settings._oauth_auth_file_exists = lambda *_: False

        def verify(provider, key, model, **kwargs):
            return {'ok':True, 'requested_model':model, 'tool_protocol':'json' if provider['provider_type'] in
                {'claude_code','openai_codex_oauth'} else 'native', 'capabilities':{
                    'authentication':'verified','chat':'verified','tool_calls':'verified',
                    'vision':'verified' if kwargs.get('test_vision') else 'not_tested'}}
        library.probe_model_provider = verify
        discovery.discover_models = lambda provider, key: {
            'models':['gemini-fixture', 'gemini-vision-fixture'] if provider.get('provider_type') == 'gemini'
                     else ['fixture-sonnet','fixture-opus'], 'availability_verified':False}
        claude.auth_status = lambda *a: {'ok':True,'installed':True,'logged_in':True}
        # Exercise the sign-in UI without starting a CLI or contacting an identity provider.
        fake_login = {'ok':True, 'state':'running', 'session_id':'fixture-login',
                      'verification_url':'http://127.0.0.1:5518/fixture-authorization'}
        claude.start_login = lambda *a: dict(fake_login)
        claude.login_status = lambda *a: dict(fake_login)
        dist = Path(os.environ.get('SYRBIO_QA_DIST') or ROOT / 'front_archive/dist')
        app = Flask(__name__, static_folder=str(dist / 'assets'), static_url_path='/assets')
        app.register_blueprint(system_bp)

        @app.before_request
        def isolate_qa_routes():
            allowed = {
                ('GET', '/api/settings'),
                ('GET', '/api/settings/model-providers/catalog'),
                ('POST', '/api/settings/model-providers/models'),
                ('POST', '/api/settings/model-providers/claude-code/status'),
                ('POST', '/api/settings/model-providers/claude-code/login'),
                ('GET', '/api/settings/model-providers/claude-code/login/fixture-login'),
            }
            if (request.path.startswith('/api/') and
                    not request.path.startswith('/api/settings/models') and
                    (request.method, request.path) not in allowed):
                abort(404)  # Never expose project reset, real auth, or update operations.

        @app.get('/')
        @app.get('/settings')
        def index():
            return send_from_directory(str(dist), 'index.html')

        @app.get('/fixture-authorization')
        def fake_authorization():
            return '<h1>Mock Claude sign-in page</h1><p>UI test only. No credentials or real authorization.</p>'

        app.run(host='0.0.0.0', port=5518, threaded=True, use_reloader=False)


if __name__ == '__main__':
    main()
