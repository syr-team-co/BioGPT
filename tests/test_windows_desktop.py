"""Offline regressions for the optional Windows installer; never start Docker here."""
import hashlib
import importlib.util
import io
from pathlib import Path
import re
from urllib.parse import unquote

import pytest


ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "packaging" / "desktop"
SPEC = importlib.util.spec_from_file_location("desktop_download", DESKTOP / "download.py")
dl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dl)
BLOB = b"BioGPT-test-chunks-with-a-short-end"
DIGEST = hashlib.sha256(BLOB).hexdigest()
URL = "https://example.invalid/data"


class Reply(io.BytesIO):
    def __init__(self, data, status=200, header=""):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Range": header}

    def geturl(self):
        return URL


@pytest.fixture
def origin(monkeypatch):
    calls = []
    monkeypatch.setattr(dl, "CHUNK", 5)
    monkeypatch.setattr(dl.time, "sleep", lambda _: None)

    def fetch(req, timeout):
        start, end = map(int, req.get_header("Range")[6:].split("-"))
        end = min(end, len(BLOB) - 1)
        calls.append(start)
        if start == 10 and calls.count(10) == 1:
            raise TimeoutError()
        return Reply(BLOB[start:end + 1], 206, f"bytes {start}-{end}/{len(BLOB)}")

    monkeypatch.setattr(dl, "urlopen", fetch)
    return calls


def test_download_combines_retries_and_recovers_corrupt_cache(tmp_path, origin):
    target = tmp_path / "target"
    cache = tmp_path / "chunks"
    dl.download(URL, target, DIGEST, cache)
    assert target.read_bytes() == BLOB
    assert origin.count(10) == 2
    # Second launch rechecks the first chunk but reuses all complete parts.
    origin.clear()
    dl.download(URL, target, DIGEST, cache)
    assert origin == [0]
    (cache / DIGEST / "2").write_bytes(b"WRONG")
    dl.download(URL, target, DIGEST, cache)
    assert target.read_bytes() == BLOB
    assert origin.count(10) == 2


def test_trickle_stream_has_a_per_piece_deadline(tmp_path, origin, monkeypatch):
    now = iter(range(0, 100_000, 50))
    monkeypatch.setattr(dl.time, "monotonic", lambda: next(now))
    with pytest.raises(TimeoutError, match="Slow download"):
        dl.download(URL, tmp_path / "target", DIGEST, tmp_path)
    assert len(origin) == 6
    assert not (tmp_path / "target").exists()


def test_plain_origin_is_still_pinned(tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "urlopen", lambda *a, **kw: Reply(BLOB))
    target = tmp_path / "target"
    dl.download(URL, target, DIGEST, tmp_path)
    assert target.read_bytes() == BLOB
    with pytest.raises(ValueError, match="Checksum mismatch"):
        dl.download(URL, target, "0" * 64, tmp_path)
    assert not target.exists()


@pytest.mark.parametrize("reply", [
    lambda: Reply(b"xx", 206, "bytes 0-4/11"),
    lambda: Reply(b"abcde", 206, "bytes 1-5/11"),
    lambda: Reply(b"abcde", 206, "bytes 0-4/9999999999"),
])
def test_invalid_range_never_published(tmp_path, origin, monkeypatch, reply):
    monkeypatch.setattr(dl, "urlopen", lambda *a, **kw: reply())
    with pytest.raises(OSError):
        dl.download(URL, tmp_path / "target", DIGEST, tmp_path)
    assert not (tmp_path / "target").exists()


def test_installer_pins_match_docker_sources():
    docker = (ROOT / "Dockerfile.backend").read_text(encoding="utf-8")
    assert re.search(r"^ARG CLAUDE_CODE_VERSION=(.*)$", docker, re.M)[1] in dl.CLAUDE
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert set(dl.WHEELS) == set(re.findall(r"https://download.pytorch.org/whl/cpu/(\S+)", unquote(requirements)))
    assert all(re.fullmatch("[a-f0-9]{64}", pin) for pin in (*dl.WHEELS.values(), *dl.CLAUDE.values()))

