"""Pinned Linux CLI installation, without touching login files or model settings.

Default: stage and test the official artifact only. --activate additionally
requires idle production services and keeps a rollback copy of the old binary.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.172.0"
URL = f"https://registry.npmjs.org/@openai/codex/-/codex-{VERSION}-linux-x64.tgz"
INTEGRITY = "YJq6Wz3PFXV5LZ0OQc3/o+gpM3pLmQ/8n8uM2zF/m0O/8zED+uSPT8Ln1KGRrqR8Q6eon9YdWlhueAunVTZ+eg=="
MEMBER = "package/vendor/x86_64-unknown-linux-musl/bin/codex"
MAX_BYTES = 256 * 1024 * 1024
MAX_BINARY_BYTES = 512 * 1024 * 1024


def safe_root(root):
    root = Path(root).absolute()
    if root != root.resolve() or not root.is_relative_to((ROOT/"instance").resolve()):
        raise ValueError("Managed CLI must be an unlinked directory under this instance/")
    return root


def extract_checked(archive, target):
    with open(archive, "rb") as f:
        if os.fstat(f.fileno()).st_size > MAX_BYTES:
            raise ValueError("Oversized Codex archive")
        if hashlib.file_digest(f, "sha512").digest() != base64.b64decode(INTEGRITY):
            raise ValueError("Official Codex archive integrity mismatch")
    with tarfile.open(archive, "r:gz") as t:
        m = t.getmember(MEMBER)
        if not m.isfile() or not 0 < m.size <= MAX_BINARY_BYTES:
            raise ValueError("Unsafe native CLI member")
        with t.extractfile(m) as src, open(target, "xb") as out:
            shutil.copyfileobj(src, out)
    os.chmod(target, 0o755)


def stage(root, archive=None):
    if os.name != "posix":
        raise ValueError("Run this Linux CLI installer inside WSL/Linux")
    root = safe_root(root)
    versions = root/"versions"
    versions.mkdir(parents=True, exist_ok=True)
    if versions.is_symlink():
        raise ValueError("Linked version directory")
    destination = versions/VERSION
    if destination.exists():
        manifest = json.loads((destination/"install.json").read_text())
        binary = destination/"codex"
        if (destination.is_symlink() or binary.is_symlink() or manifest.get("version") != VERSION
                or hashlib.file_digest(binary.open("rb"), "sha256").hexdigest() != manifest["binary_sha256"]):
            raise ValueError("Existing staged CLI differs; no replacement performed")
        return binary
    with tempfile.TemporaryDirectory(prefix=".codex-stage-", dir=versions) as tmp:
        work = Path(tmp)
        if archive is None:
            archive = work/"official.tgz"
            with urllib.request.urlopen(URL, timeout=30) as response, archive.open("xb") as out:
                total = 0
                while chunk := response.read(1024*1024):
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise ValueError("Oversized Codex download")
                    out.write(chunk)
        binary = work/"codex"
        extract_checked(archive, binary)
        clean = dict(os.environ, CODEX_HOME=str(work/"empty-home"))
        clean.pop("CODEX_API_KEY", None)
        result = subprocess.run([str(binary), "--version"], env=clean, cwd=work,
            capture_output=True, text=True, timeout=15, check=True)
        if result.stdout.strip() != "codex-cli " + VERSION:
            raise ValueError("Unexpected Codex native version")
        with binary.open("rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        (work/"install.json").write_text(json.dumps({"version": VERSION, "source": URL,
            "archive_sha512": INTEGRITY, "binary_sha256": sha, "login_touched": False}, indent=2)+"\n")
        # Keep the downloaded tarball out of the selected native installation.
        destination.mkdir()
        os.replace(binary, destination/"codex")
        os.replace(work/"install.json", destination/"install.json")
    return destination/"codex"


def assert_idle():
    result = subprocess.run(["docker", "exec", "syrbiogpt-backend-1", "python",
        "scripts/deployment_bootstrap.py", "idle"], capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise RuntimeError("CLI activation requires verified idle production; nothing switched")


def activate(root, binary, *, guard=assert_idle):
    root = safe_root(root)
    binary = Path(binary)
    if binary != root/"versions"/VERSION/"codex" or binary.is_symlink():
        raise ValueError("Only the staged, pinned native binary can be activated")
    target = root/"lib/vendor/x86_64-unknown-linux-musl/bin/codex"
    wrapper = root/"bin/codex"
    if (target.resolve() != target or target.is_symlink() or not target.is_file()
            or wrapper.is_symlink() or not wrapper.is_file()):
        raise ValueError("Expected an existing ordinary managed CLI installation")
    manifest = json.loads((binary.parent/"install.json").read_text())
    with binary.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != manifest["binary_sha256"]:
            raise ValueError("Staged CLI changed; nothing switched")
    guard()
    with target.open("rb") as f:
        old_sha = hashlib.file_digest(f, "sha256").hexdigest()
    rollback = root/"versions"/("rollback-"+old_sha[:16])
    if rollback.is_symlink():
        raise ValueError("Linked rollback directory")
    rollback.mkdir(exist_ok=True)
    old = rollback/"codex"
    if not old.exists():
        shutil.copy2(target, old)
    if old.is_symlink() or hashlib.file_digest(old.open("rb"), "sha256").hexdigest() != old_sha:
        raise ValueError("Rollback copy differs; nothing switched")
    with tempfile.TemporaryDirectory(prefix=".codex-switch-", dir=target.parent) as tmp:
        replacement = Path(tmp)/"codex"
        shutil.copy2(binary, replacement)
        guard()  # A new task or failed check wins over a late activation.
        os.replace(replacement, target)
    return {"version": VERSION, "activated": True, "rollback": str(old), "login_touched": False}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive", type=Path)
    ap.add_argument("--activate", action="store_true")
    args = ap.parse_args()
    root = ROOT/"instance/codex-cli"
    binary = stage(root, args.archive)
    print(json.dumps(activate(root, binary) if args.activate else {
        "version": VERSION, "staged_binary": str(binary), "activated": False, "login_touched": False}))
