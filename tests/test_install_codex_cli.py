import base64
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile

import pytest

from scripts import install_codex_cli as installer


@pytest.fixture
def install_packet(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "ROOT", tmp_path)
    root = tmp_path/"instance/codex-cli"
    artifact = tmp_path/"synthetic.tgz"
    raw = b"#!/bin/sh\necho codex-cli 0.172.0\n"
    with tarfile.open(artifact, "w:gz") as t:
        info = tarfile.TarInfo(installer.MEMBER);info.size = len(raw)
        t.addfile(info, io.BytesIO(raw))
    monkeypatch.setattr(installer, "INTEGRITY", base64.b64encode(hashlib.sha512(artifact.read_bytes()).digest()).decode())
    return root, artifact


@pytest.mark.skipif(os.name != "posix", reason="Linux native CLI installer")
def test_stage_is_offline_checked_and_does_not_touch_login(install_packet):
    root, archive = install_packet
    binary = installer.stage(root, archive)
    assert binary == root/"versions"/installer.VERSION/"codex"
    assert not (root/"lib").exists()
    assert installer.stage(root, archive) == binary
    assert json.loads((binary.parent/"install.json").read_text())["login_touched"] is False


@pytest.mark.skipif(os.name != "posix", reason="Linux native CLI installer")
def test_activation_requires_idle_and_retains_exact_rollback(install_packet):
    root, archive = install_packet
    binary = installer.stage(root, archive)
    target = root/"lib/vendor/x86_64-unknown-linux-musl/bin/codex"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous native binary")
    (root/"bin").mkdir();(root/"bin/codex").write_text("existing wrapper")
    def busy():raise RuntimeError("busy")
    with pytest.raises(RuntimeError, match="busy"):
        installer.activate(root, binary, guard=busy)
    assert target.read_bytes() == b"previous native binary"
    called=[]
    result = installer.activate(root, binary, guard=lambda:called.append(True))
    assert len(called) == 2 and target.read_bytes() == binary.read_bytes()
    assert Path(result["rollback"]).read_bytes() == b"previous native binary"


def test_archive_integrity_and_root_scope_are_enforced(install_packet, tmp_path, monkeypatch):
    _, archive = install_packet
    monkeypatch.setattr(installer, "INTEGRITY", base64.b64encode(b"x"*64).decode())
    with pytest.raises(ValueError, match="integrity"):
        installer.extract_checked(archive, tmp_path/"no-binary")
    assert not (tmp_path/"no-binary").exists()
    with pytest.raises(ValueError):installer.safe_root(tmp_path/"outside")


def test_docker_and_managed_install_use_the_same_pinned_artifact():
    text = (Path(__file__).resolve().parents[1]/"Dockerfile.backend").read_text()
    assert "ARG CODEX_CLI_VERSION="+installer.VERSION in text
    assert "ARG CODEX_CLI_SHA512="+installer.INTEGRITY in text
    assert "codex-${CODEX_CLI_VERSION}-linux-x64.tgz" in text
