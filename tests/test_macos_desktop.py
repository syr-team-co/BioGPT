"""Offline checks for the architecture pins and an optional packaged macOS app."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import runpy
import stat
import struct
import tarfile
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
DOWNLOAD = ROOT / "packaging/desktop/download.py"
SOURCE = (ROOT / "Dockerfile.backend").read_text("utf-8")
PINS = dict(re.findall(r"^ARG ((?:CODEX_CLI|CLAUDE_CODE)_\w+)=(\S+)", SOURCE, re.M))


@pytest.mark.parametrize("machine,cli,arch", [
    ("arm64", "arm64", "aarch64"), ("aarch64", "arm64", "aarch64"),
    ("amd64", "x64", "x86_64"), ("x86_64", "x64", "x86_64"),
])
def test_download_pins(tmp_path, monkeypatch, machine, cli, arch):
    module = runpy.run_path(str(DOWNLOAD))
    for key, value in PINS.items():
        monkeypatch.setenv(key, value)
    expected = module["pins"](machine, PINS["CODEX_CLI_VERSION"],
                              PINS["CLAUDE_CODE_VERSION"], PINS["CODEX_CLI_SHA512"])
    assert expected[:2] == (cli, arch)
    assert len(base64.b64decode(expected[2], validate=True)) == 64
    assert len(bytes.fromhex(expected[3])) == 32

    urls = []

    def fake(url, dest, digest, cache):
        assert url.startswith("https://")
        urls.append(url)
        content = b"fixture"
        if dest.name == "codex.tgz":
            assert url.endswith(f"linux-{cli}.tgz")
            assert digest == base64.b64decode(expected[2]).hex()
            with tarfile.open(dest, "w:gz") as tgz:
                item = tarfile.TarInfo(f"package/vendor/{arch}-unknown-linux-musl/bin/codex")
                item.size = len(content)
                tgz.addfile(item, io.BytesIO(content))
        else:
            if dest.name == "claude":
                assert url.endswith(f"/linux-{cli}/claude")
                assert digest == expected[3]
            else:
                assert digest == expected[4][dest.name]
                assert len(bytes.fromhex(digest)) == 32
                assert dest.name.endswith(arch + ".whl")
            dest.write_bytes(content)

    monkeypatch.setitem(module["prepare"].__globals__, "download", fake)
    (tmp_path / "requirements.txt").write_bytes((ROOT / "requirements.txt").read_bytes())
    module["prepare"](tmp_path, tmp_path, machine)
    assert len(urls) == 4
    requirements = (tmp_path / "assets/requirements.txt").read_text()
    assert "download.pytorch.org" not in requirements
    assert requirements.count("file:///assets/") == 2
    assert (tmp_path / "tools/codex").read_bytes() == b"fixture"
    with pytest.raises(ValueError):
        module["pins"]("unsupported", "", "", "")


def test_app_archive():
    archive = Path(os.getenv("BIOGPT_MAC_TEST_ZIP", ROOT / "release/macos/BioGPT-macOS.zip"))
    if "BIOGPT_MAC_TEST_ZIP" not in os.environ and not archive.is_file():
        pytest.skip("Run after node packaging/macos/build.mjs")
    manifest = json.loads(Path(str(archive) + ".manifest.json").read_text("utf-8"))
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert sha == manifest["sha256"] == Path(str(archive) + ".sha256").read_text().split()[0]
    prefix = "BioGPT.app/Contents/"
    with zipfile.ZipFile(archive) as bundle:
        assert sorted(x.filename for x in bundle.infolist() if not x.is_dir()) == sorted(
            x["file"] for x in manifest["files"])
        for f in manifest["files"]:
            assert f["file"].startswith(prefix)
            assert hashlib.sha256(bundle.read(f["file"])).hexdigest() == f["sha256"]
        plist = plistlib.loads(bundle.read(prefix + "Info.plist"))
        assert plist["CFBundlePackageType"] == "APPL"
        exe = prefix + "MacOS/" + plist["CFBundleExecutable"]
        mode = bundle.getinfo(exe).external_attr >> 16
        assert stat.S_ISREG(mode) and stat.S_IMODE(mode) == 0o755
        icon = bundle.read(prefix + "Resources/" + plist["CFBundleIconFile"])
        assert struct.unpack_from(">4sI", icon) == (b"icns", len(icon))
        payload = bundle.read(prefix + "Resources/BioGPT.zip")
        executable = bundle.read(exe)
    digest = hashlib.sha256(payload).hexdigest()
    assert manifest["payload"] == digest
    for marker in (b"/tmp/biogpt-macbuild-", b":\\Users\\", b"/packaging/macos/main.go"):
        assert marker not in executable  # go -trimpath
    assert struct.unpack_from(">II", executable) == (0xCAFEBABE, 2)
    end = 48
    for i, cpu in enumerate((0x01000007, 0x0100000C)):
        arch, sub, offset, length, align = struct.unpack_from(">IIIII", executable, 8 + i*20)
        assert arch == cpu and align == 14 and offset % (1 << align) == 0 and offset >= end
        end = offset + length
        assert end <= len(executable)
        assert struct.unpack_from("<IIII", executable, offset) == (0xFEEDFACF, arch, sub, 2)
        assert digest.encode() in executable[offset:end]
    assert end == len(executable)

    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        assert sorted(z.namelist()) == sorted(f["name"] for f in manifest["application"])
        assert {"LICENSE", ".env.example", "Dockerfile.backend", "scripts/desktop_download.py",
                "front_archive/dist/index.html", "docker-compose.mapcore.yml"}.issubset(z.namelist())
        for f in manifest["application"]:
            name = PurePosixPath(f["name"])
            assert not name.is_absolute()
            assert not {"..", ".git", "instance", "files", ".env", "auth.json", ".aws",
                        "node_modules", ".biolab", ".codex", ".claude", "secrets"}.intersection(name.parts[:1])
            assert not {".env", "auth.json", ".git", ".claude", ".codex", ".."}.intersection(name.parts)
            assert name.suffix.lower() not in {".cs", ".ps1", ".pfx", ".pem", ".key", ".sqlite", ".map", ".exe"}
            content = z.read(f["name"])
            assert hashlib.sha256(content).hexdigest() == f["sha256"]
            assert not re.search(
                rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|"
                rb"\b(?:sk-(?:proj-|ant-)?[\w-]{32,}|github_pat_\w{40,}|gh[pousr]_\w{30,}|AIza[\w-]{35})\b",
                content,
            ), f["name"]
