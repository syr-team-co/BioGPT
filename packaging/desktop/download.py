"""Content-pinned Linux dependencies for the desktop installers."""
import base64
import concurrent.futures
import hashlib
import http.client
import os
from pathlib import Path
import platform
import re
import shutil
import tarfile
import time
from urllib.request import Request, urlopen

CHUNK = 2 * 1024 * 1024
MAX_SIZE = 512 * 1024 * 1024


def retry(operation):
    for i in range(6):
        try:
            return operation()
        except (OSError, http.client.HTTPException):
            if i == 5:
                raise
            time.sleep(min(2 ** i, 10))


def download(url, dest, digest, cache):
    """Keep completed pieces in a BuildKit cache; trust only the final digest."""
    pieces = cache / digest
    pieces.mkdir(exist_ok=True, parents=True)

    def transfer(index, total=None):
        low = index * CHUNK
        high = min(low + CHUNK, total or MAX_SIZE) - 1
        part = pieces / str(index)
        if total and part.is_file() and part.stat().st_size == high - low + 1:
            return total
        req = Request(url, headers={'Range': f'bytes={low}-{high}', 'Accept-Encoding': 'identity'})
        with urlopen(req, timeout=24) as response:
            if response.geturl().split(':')[0] != 'https':
                raise ValueError('Expected HTTPS')
            if response.status == 200 and not index:  # Origin does not implement ranges
                with dest.open('wb') as out:
                    while block := response.read(131072):
                        if out.tell() + len(block) > MAX_SIZE:
                            raise ValueError('File too large')
                        out.write(block)
                return None
            header = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
            if response.status != 206 or not header:
                raise OSError('Missing content range')
            start, end, size = map(int, header.groups())
            if not (0 < size <= MAX_SIZE) or size != (total or size) or start != low or end != min(high, size - 1):
                raise OSError('Unexpected range')
            # Socket timeouts alone never fire on a stream trickling a few
            # bytes every second. Bound this *piece*, not the entire download.
            data = bytearray()  # At most one chunk per active connection.
            started = time.monotonic()
            while len(data) <= end - start:
                block = response.read1(min(128 * 1024, end - start + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
                if time.monotonic() - started > 45:
                    raise TimeoutError("Slow download. Retrying this part")
            if len(data) != end - start + 1:
                raise OSError('Incomplete download')
            temp = part.with_suffix('.tmp')
            temp.write_bytes(data)
            temp.replace(part)
            return size

    for attempt in range(2):
        total = retry(lambda: transfer(0))
        if total:
            count = (total + CHUNK - 1) // CHUNK
            def get_part(i):
                retry(lambda: transfer(i, total))
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                completed = pool.map(get_part, range(1, count))
                with dest.open('wb') as out:
                    for index in range(count):
                        if index:
                            next(completed)
                        with (pieces / str(index)).open('rb') as data:
                            shutil.copyfileobj(data, out)
                        if index % 5 == 0 or index == count - 1:
                            print(f'BIOGPT_DOWNLOAD {dest.name.split("-")[0]} {out.tell() * 100 // total}%')
        algorithm = 'sha512' if len(digest) == 128 else 'sha256'
        with dest.open('rb') as data:
            if hashlib.file_digest(data, algorithm).hexdigest() == digest:
                return
        # No partial file is installed. Retry once in case a cached piece is damaged.
        dest.unlink()
        for part in pieces.iterdir():
            if part.name.isdecimal():
                part.unlink()
    raise ValueError('Checksum mismatch: ' + dest.name)


# SHA-256 values from the CPU wheel index and the upstream versioned CLI manifest.
WHEELS = {
    'torch-2.7.1+cpu-cp311-cp311-manylinux_2_28_x86_64.whl':
        'a1684793e352f03fa14f78857e55d65de4ada8405ded1da2bf4f452179c4b779',
    'torchvision-0.22.1+cpu-cp311-cp311-manylinux_2_28_x86_64.whl':
        '4e0cbc165a472605d0c13da68ae22e84b17a6b815d5e600834777823e1bcb658',
}
CLAUDE = {'2.1.287': '3920489a5109cff5786a1a392c25277408ff22bc796d5edb9c16a60e5a1718f0'}

# Official npm dist.integrity, Claude versioned release manifest and PyTorch
# CPU wheel index. The arm64 torchvision wheel has no "+cpu" suffix.
ARM_CODEX = {'0.172.0': 'qLH5VdeTkPlknWgKkU11IlGMyyxKXp9vcj65libT3Zp4P3Kt7gEbK4YDXlDBqWtA09+fGnIUpWERs6BaNo86DA=='}
ARM_CLAUDE = {'2.1.287': 'e4daf793d1e74fb0d9874dd09e98690bbfd7be515f78a87fd05b9e2b4bb33b03'}
ARM_WHEELS = {
    'torch-2.7.1+cpu-cp311-cp311-manylinux_2_28_aarch64.whl':
        '5fe6045b8f426bf2d0426e4fe009f1667a954ec2aeb82f1bd0bf60c6d7a85445',
    'torchvision-0.22.1-cp311-cp311-manylinux_2_28_aarch64.whl':
        '8b4a53a6067d63adba0c52f2b8dd2290db649d642021674ee43c0c922f0c6a69',
}


def pins(machine, codex, claude, sha512):
    if machine in ('arm64', 'aarch64'):
        return 'arm64', 'aarch64', ARM_CODEX[codex], ARM_CLAUDE[claude], ARM_WHEELS
    if machine in ('amd64', 'x86_64'):
        return 'x64', 'x86_64', sha512, CLAUDE[claude], WHEELS
    raise ValueError('Unsupported Linux architecture: ' + machine)


def prepare(root, cache, machine):
    assets = root / 'assets'
    assets.mkdir()
    tools = root / 'tools'
    tools.mkdir()
    codex = os.environ['CODEX_CLI_VERSION']
    claude = os.environ['CLAUDE_CODE_VERSION']
    cli, target, integrity, checksum, wheels = pins(machine, codex, claude, os.environ['CODEX_CLI_SHA512'])
    archive = assets / 'codex.tgz'
    download(f'https://registry.npmjs.org/@openai/codex/-/codex-{codex}-linux-{cli}.tgz',
             archive, base64.b64decode(integrity, validate=True).hex(), cache)
    with tarfile.open(archive) as src:
        binary = src.getmember(f'package/vendor/{target}-unknown-linux-musl/bin/codex')
        if not binary.isfile():
            raise ValueError('Missing Codex binary')
        with src.extractfile(binary) as reader, (tools / 'codex').open('wb') as writer:
            shutil.copyfileobj(reader, writer)
    archive.unlink()
    download(f'https://downloads.claude.ai/claude-code-releases/{claude}/linux-{cli}/claude',
             tools / 'claude', checksum, cache)
    for binary in tools.iterdir():
        binary.chmod(0o755)
    req = (root / 'requirements.txt').read_text()
    for name, digest in wheels.items():
        # Replace only a source pin for the very same package and version.
        source = name.replace('aarch64', 'x86_64').replace('0.22.1-cp311', '0.22.1+cpu-cp311')
        prefix = 'https://download.pytorch.org/whl/cpu/'
        link = prefix + source.replace('+', '%2B')
        if source not in WHEELS or req.count(link) != 1:
            raise ValueError('Update desktop wheel checksums to match requirements.txt')
        download(prefix + name.replace('+', '%2B'), assets / name, digest, cache)
        req = req.replace(link, (Path('/assets') / name).as_uri())
    (assets / 'requirements.txt').write_text(req)


if __name__ == '__main__':
    prepare(Path('/'), Path('/var/cache/biogpt'), platform.machine())

