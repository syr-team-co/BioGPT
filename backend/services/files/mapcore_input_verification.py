"""Check frozen artifact inputs outside SQL transactions, with bounded host I/O."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from threading import Lock
from time import monotonic

from backend.services.mapcore.read_models import pinned_payloads
from backend.services.mapcore.store import MapCoreConflict
from backend.services.shared.performance_trace import record_event, span

# Shared across concurrent Runs in this process. Never cache file data or approval.
_READERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="input-check")
_CACHE_LIMIT = 4096
_CACHE_SECONDS = 15 * 60
_cache = OrderedDict()
_lock = Lock()


def _lookup(key):
    with _lock:
        item = _cache.get(key)
        if item is not None:
            when, digest = item
            if monotonic() - when < _CACHE_SECONDS:
                _cache.move_to_end(key)
                return digest
            del _cache[key]
    return None


def _remember(key, digest):
    with _lock:
        _cache[key] = (monotonic(), digest)
        _cache.move_to_end(key)
        if len(_cache) > _CACHE_LIMIT:
            _cache.popitem(last=False)


def _check(fs, project_id, ref, expected):
    aid, revision, relative = ref
    changed = "Confirmed input changed or is missing: " + relative
    try:
        path = fs.ordinary_path(relative)
        info = path.lstat()
        if info.st_size != expected.get("bytes") or not expected.get("sha256"):
            raise MapCoreConflict(changed)
        # Conservative on filesystems without usable inodes or sub-second change times.
        reusable = info.st_ino > 0 and info.st_ctime_ns % 1_000_000_000 != 0
        key = (project_id, fs.root, relative, aid, revision, fs.file_identity(info))
        hit = _lookup(key) if reusable else None
        digest = fs.regular_digest(path, info, cached_digest=hit)
    except FileNotFoundError as exc:
        raise MapCoreConflict(changed) from exc
    if digest != expected["sha256"]:
        raise MapCoreConflict(changed)
    if reusable and hit is None:
        _remember(key, digest)
    return info.st_size, hit is not None


def verify_inputs(service, contract):
    """Re-read all pinned versions on every boundary, then check each physical input."""
    fs = service._filesystem()
    refs = list(dict.fromkeys((r["artifact_id"], r["artifact_revision"], r["path"])
                             for r in contract.get("input_refs", ())))
    if not refs:
        return
    with span("run.input_versions", file_count=len(refs)), service.store.read_snapshot() as conn:
        versions = pinned_payloads(
            conn, service.project_id, "artifact",
            ({"entity_id": aid, "revision": rev} for aid, rev, _ in refs),
            fields=("sha256", "bytes"), include_deleted=False,
        )
    if any(ref[:2] not in versions for ref in refs):
        raise MapCoreConflict("Confirmed input identity is missing; replan before running")

    def check(ref):
        return _check(fs, service.project_id, ref, versions[ref[:2]])

    with span("run.input_files", file_count=len(refs)):
        stats = []
        if len(refs) < 4:
            stats = [check(ref) for ref in refs]
        else:
            # Bound outstanding work per Run. Drain the batch even on error, so no
            # reader outlives verification or competes with later cleanup.
            for start in range(0, len(refs), 32):
                batch = [_READERS.submit(check, r) for r in refs[start:start + 32]]
                wait(batch)
                stats.extend(job.result() for job in batch)
        record_event("run.input_digest_reuse", file_count=sum(hit for _, hit in stats),
                     bytes=sum(size for size, hit in stats if hit))
