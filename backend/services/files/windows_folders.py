"""A local browser can request the native picker, never specify a host path."""
import json
import os
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlsplit


_SUFFIX = re.compile(r' - Win-[0-9a-f]{16}$', re.I)
_REQUEST = re.compile(r'[0-9a-f]{48}')
DEADLINE = 300
READ_ONLY = 'Windows data in raw/ is read-only. Save changes in outputs/ or Studio.'
DISCONNECTED = 'The Windows folder is disconnected. Reopen the original folder in Workspace.'


def linked(root):
    root = Path(root)
    return bool(_SUFFIX.search(root.name)) and (root / '.windows-input').is_file()


def mounted(root):
    raw = Path(root) / 'raw'
    try:
        return raw.is_dir() and not raw.is_symlink() and bool(os.statvfs(raw).f_flag & os.ST_RDONLY)
    except (OSError, AttributeError):
        return False


def guard_runtime(root):
    if linked(root) and not mounted(root):
        raise ValueError(DISCONNECTED)


def guard_write(root, relative):
    first = str(relative).replace('\\', '/').strip('/').split('/')[0].casefold()
    if first in {'', '.', 'raw', '.windows-input'} and linked(root):
        raise ValueError(READ_ONLY)


def guard_file_path(target):
    target = Path(os.path.abspath(target))
    for parent in (target, *target.parents):
        if _SUFFIX.search(parent.name):
            guard_write(parent, target.relative_to(parent))


def _spool():
    return Path(__file__).resolve().parents[3] / 'instance' / 'windows-picker'


def available():
    try:
        return (os.environ.get('BIOGPT_WINDOWS_FOLDERS') == '1' and
                -5 <= time.time() - (_spool() / 'ready').stat().st_mtime < 22)
    except OSError:
        return False


def begin(request):
    origin = urlsplit(request.headers.get('Origin', ''))
    if (origin.scheme not in ('http', 'https') or origin.hostname not in ('localhost', '127.0.0.1', '::1')
            or request.headers.get('Sec-Fetch-Site', 'same-origin') != 'same-origin'
            or request.headers.get('X-BioGPT-Picker') != 'native' or request.args
            or request.get_data(cache=False)):
        raise PermissionError('Use Open Windows folder from the local BioGPT window.')
    if not available():
        raise ValueError('Windows folder picker is offline. Start BioGPT from WSL on this computer.')
    token = secrets.token_hex(24)
    pending = _spool() / 'pending'
    try:
        with pending.open('x', encoding='ascii') as stream:
            stream.write(token)
    except FileExistsError:
        raise ValueError('A folder picker is already open. Check the Windows dialog.') from None
    return {'id': token, 'status': 'pending'}


def result(token, files_root):
    if not _REQUEST.fullmatch(token):
        raise ValueError('Invalid picker request.')
    spool = _spool()
    response = spool / (token + '.json')
    if not response.is_file():
        try:
            pending = spool / 'pending'
            if (time.time() - pending.stat().st_mtime < DEADLINE and
                    pending.read_text(encoding='ascii') == token):
                return {'status': 'pending'}
        except FileNotFoundError:
            pass
        if not response.is_file():
            raise ValueError('Folder selection expired. Open the picker again.')
    if response.is_symlink() or response.stat().st_size > 4096:
        raise ValueError('Invalid picker response.')
    reply = json.loads(response.read_text(encoding='utf-8-sig'))
    if reply.get('status') == 'cancelled':
        return {'status': 'cancelled'}
    if reply.get('status') != 'ready':
        errors = {
            'project_overlap': 'Choose a data folder outside the BioGPT installation.',
            'project_conflict': 'This folder no longer matches the linked project. Choose the original folder.',
            'source_changed': 'The selected folder has changed identity. The existing project was not rebound.',
            'reparse': 'Choose a local data folder, not a shortcut, link or junction.',
            'invalid_directory': 'Choose a regular local data folder.',
            'local_drive': 'Choose a folder on a local fixed drive, not a network or removable drive.',
            'choose_data_only': 'Choose a specific data folder, not a drive, system or user directory.',
        }
        raise ValueError(errors.get(reply.get('reason'), 'Could not connect the folder read-only. Check WSL and try again.'))
    name = reply.get('name')
    if not isinstance(name, str) or not _SUFFIX.search(name) or any(c in name for c in '/\\:\0') or name.startswith('.'):
        raise ValueError('Invalid picker project.')
    root = Path(files_root) / name
    if root.is_symlink() or not linked(root) or not mounted(root):
        raise ValueError(DISCONNECTED)
    return {'status': 'ready', 'name': name, 'path': root.as_posix()}
