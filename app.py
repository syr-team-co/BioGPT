import os
os.environ["ANONYMIZED_TELEMETRY"] = "False"
os.environ.setdefault("EVENTLET_NO_GREENDNS", "yes")
from app_config import CONFIG

# ⚡ eventlet monkey patch - only when a process actually needs eventlet.
# The HTTP backend defaults to SocketIO threading mode because eventlet WSGI
# caused multi-second response latency for normal REST routes in Docker.
import sys
socketio_async_mode = os.environ.get("BIOLAB_SOCKETIO_ASYNC_MODE", "threading").strip().lower()
needs_eventlet = socketio_async_mode == "eventlet"
if needs_eventlet:
    try:
        import eventlet

        eventlet.monkey_patch()
    except Exception as e:
        print(f"[WARN] eventlet monkey_patch skipped: {e}")

import re
from flask_socketio import emit, join_room, leave_room
from backend.app_factory import create_app
from backend.extensions import socketio
from backend.services.shared.preflight_service import run_startup_preflight
'''
[部署]
编号  |  服务          |   端口
 1   |   前端          |    5002
 2    |  后端          |    5000
 3    | 静态资源代理    |    5001
'''


UPLOAD_FOLDER="./files"
BACKEND_DEPLOY_PORT = CONFIG.backend_port
STATIC_DEPLOY_PORT = CONFIG.static_port
FILE_URL_PREFIX = CONFIG.file_base_url

# === 【关键】获取当前文件所在目录的绝对路径 ===
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FILES_DIR = os.path.join(BASE_DIR, 'files')
LOGS_DIR = os.path.join(BASE_DIR, 'logs')

print(f"--- Server Starting ---")
print(f"Base Directory: {BASE_DIR}")
print(f"Files Directory: {FILES_DIR}")
print(f"Logs Directory: {LOGS_DIR}")

app = create_app()

# === WebSocket 事件处理 ===
@socketio.on('join')
def on_join(data):
    room = data.get('room')
    if room:
        join_room(room)
        print(f"🔌 Client joined room: {room}")
        emit('system_message', {'msg': f'Joined {room}'})

@socketio.on('leave')
def on_leave(data):
    room = data.get('room')
    if room:
        leave_room(room)
        print(f"🔌 Client left room: {room}")

def extract_code_and_image_names(text):
    # 正则表达式匹配Python代码
    code_pattern = r'python(.*?)'
    python_code = re.search(code_pattern, text, re.DOTALL).group(1).strip()

    # 正则表达式匹配【】中的图像名
    image_name_pattern = r'【(.*?)】'


    # 使用正则表达式提取图像名
    image_name_match = re.search(image_name_pattern, text)
    image_name = image_name_match.group(1) if image_name_match else ''

    return python_code, image_name

def _register_blueprints() -> None:
    from backend.routes.registry import register_blueprints

    register_blueprints(app)


if __name__ == '__main__':
    print("🚀 BioLab Project Workspace is starting...")
    preflight = run_startup_preflight(CONFIG)
    for line in preflight.render_lines():
        print(line)
    if not preflight.ok:
        sys.exit(1)

    _register_blueprints()
    from backend.services.runtime.runtime_idle_reaper_service import (
        start_runtime_idle_reaper,
    )
    start_runtime_idle_reaper()
    from backend.services.runtime.native_session_reaper_service import (
        start_native_session_reaper,
    )
    start_native_session_reaper()

    if not (CONFIG.openai_api_key or "").strip():
        print("⚠️ OPENAI_API_KEY is empty. LLM features will fail until configured.")
    print("   - Primary Worker: Ready")
    print("   - Project Flow: Ready")
    print("   - Worker Team: Ready")
    # ⚡ 使用 socketio.run 替代 app.run
    run_kwargs = {}
    if socketio_async_mode == "threading":
        run_kwargs["allow_unsafe_werkzeug"] = True
    socketio.run(
        app,
        debug=False,
        use_reloader=False,
        host=CONFIG.backend_host,
        port=CONFIG.backend_port,
        **run_kwargs,
    )
else:
    _register_blueprints()
