from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone

JOB_STATUS_PENDING = "PENDING"
JOB_STATUS_RUNNING = "RUNNING"
JOB_STATUS_SUCCEEDED = "SUCCEEDED"
JOB_STATUS_FAILED = "FAILED"
JOB_STATUS_CANCELLED = "CANCELLED"
JOB_STATUS_TIMEOUT = "TIMEOUT"

_TERMINAL_STATUSES = {
    JOB_STATUS_SUCCEEDED,
    JOB_STATUS_FAILED,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_TIMEOUT,
}

_STATUS_ALIASES = {
    "SUCCESS": JOB_STATUS_SUCCEEDED,
    "COMPLETED": JOB_STATUS_SUCCEEDED,
    "DONE": JOB_STATUS_SUCCEEDED,
    "ERROR": JOB_STATUS_FAILED,
    "IN_PROGRESS": JOB_STATUS_RUNNING,
}

_ALLOWED_TRANSITIONS = {
    JOB_STATUS_PENDING: {JOB_STATUS_RUNNING, JOB_STATUS_CANCELLED, JOB_STATUS_FAILED, JOB_STATUS_TIMEOUT},
    JOB_STATUS_RUNNING: {JOB_STATUS_SUCCEEDED, JOB_STATUS_FAILED, JOB_STATUS_CANCELLED, JOB_STATUS_TIMEOUT},
    JOB_STATUS_SUCCEEDED: set(),
    JOB_STATUS_FAILED: set(),
    JOB_STATUS_CANCELLED: set(),
    JOB_STATUS_TIMEOUT: set(),
}


@dataclass(frozen=True)
class JobTransitionResult:
    ok: bool
    previous_status: str
    new_status: str
    reason: str = ""


@dataclass(frozen=True)
class JobSweepReport:
    scanned: int
    timed_out: int
    timed_out_ids: tuple[int, ...]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_job_status(raw_status: str | None) -> str:
    if raw_status is None:
        return JOB_STATUS_PENDING
    clean = str(raw_status).strip().upper()
    if not clean:
        return JOB_STATUS_PENDING
    return _STATUS_ALIASES.get(clean, clean)


def is_terminal_status(status: str | None) -> bool:
    return normalize_job_status(status) in _TERMINAL_STATUSES


def can_transition_status(current_status: str | None, target_status: str | None) -> bool:
    current = normalize_job_status(current_status)
    target = normalize_job_status(target_status)
    if current == target:
        return True
    if current in _TERMINAL_STATUSES:
        return False
    return target in _ALLOWED_TRANSITIONS.get(current, set())


def get_job_timeout_seconds(default_seconds: int = 900) -> int:
    raw = os.environ.get("META_JOB_TIMEOUT_SECONDS", "")
    if not raw:
        return default_seconds
    try:
        value = int(raw)
        return value if value > 10 else default_seconds
    except (TypeError, ValueError):
        return default_seconds


def job_log_path(logs_dir: str, job_id: int) -> str:
    return os.path.join(logs_dir, f"job_{job_id}.log")


def job_heartbeat_path(logs_dir: str, job_id: int) -> str:
    return os.path.join(logs_dir, f"job_{job_id}.heartbeat")


def touch_job_heartbeat(logs_dir: str, job_id: int, at: datetime | None = None) -> str:
    os.makedirs(logs_dir, exist_ok=True)
    beat_time = at or utc_now()
    heartbeat_file = job_heartbeat_path(logs_dir, job_id)
    with open(heartbeat_file, "w", encoding="utf-8") as f:
        f.write(beat_time.isoformat())
    return heartbeat_file


def _mtime_to_utc(path: str) -> datetime:
    return datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc)


def get_last_job_signal(logs_dir: str, job_id: int) -> datetime | None:
    heartbeat_file = job_heartbeat_path(logs_dir, job_id)
    if os.path.exists(heartbeat_file):
        return _mtime_to_utc(heartbeat_file)

    log_file = job_log_path(logs_dir, job_id)
    if os.path.exists(log_file):
        return _mtime_to_utc(log_file)

    return None


def create_job(
    db_session,
    job_model,
    file_id: int,
    *,
    initial_status: str = JOB_STATUS_PENDING,
):
    status = normalize_job_status(initial_status)
    now = utc_now()
    job = job_model(file_id=file_id, status=status, started_at=now)
    db_session.add(job)
    db_session.commit()
    return job


def transition_job_state(
    db_session,
    job_model,
    job_id: int,
    target_status: str,
    *,
    error_message: str | None = None,
    force: bool = False,
) -> JobTransitionResult:
    job = db_session.query(job_model).get(job_id)
    if not job:
        return JobTransitionResult(False, "", normalize_job_status(target_status), "job_not_found")

    previous = normalize_job_status(job.status)
    new_status = normalize_job_status(target_status)
    if not force and not can_transition_status(previous, new_status):
        return JobTransitionResult(False, previous, new_status, "invalid_transition")

    now = utc_now()
    job.status = new_status

    if new_status == JOB_STATUS_RUNNING and not job.started_at:
        job.started_at = now

    if new_status in _TERMINAL_STATUSES:
        job.finished_at = now
    elif new_status in (JOB_STATUS_PENDING, JOB_STATUS_RUNNING):
        job.finished_at = None

    if error_message is not None:
        job.error_message = str(error_message)[:2000]
    elif new_status in (JOB_STATUS_RUNNING, JOB_STATUS_SUCCEEDED):
        job.error_message = None

    db_session.commit()
    return JobTransitionResult(True, previous, new_status, "")


def mark_job_running(db_session, job_model, job_id: int, *, force: bool = False) -> JobTransitionResult:
    return transition_job_state(db_session, job_model, job_id, JOB_STATUS_RUNNING, force=force)


def mark_job_succeeded(db_session, job_model, job_id: int, *, force: bool = False) -> JobTransitionResult:
    return transition_job_state(db_session, job_model, job_id, JOB_STATUS_SUCCEEDED, force=force)


def mark_job_failed(
    db_session,
    job_model,
    job_id: int,
    message: str,
    *,
    force: bool = True,
) -> JobTransitionResult:
    return transition_job_state(
        db_session,
        job_model,
        job_id,
        JOB_STATUS_FAILED,
        error_message=message,
        force=force,
    )


def mark_job_timeout(
    db_session,
    job_model,
    job_id: int,
    message: str,
    *,
    force: bool = True,
) -> JobTransitionResult:
    return transition_job_state(
        db_session,
        job_model,
        job_id,
        JOB_STATUS_TIMEOUT,
        error_message=message,
        force=force,
    )


def sweep_stale_jobs(
    db_session,
    job_model,
    *,
    logs_dir: str,
    timeout_seconds: int | None = None,
    file_id: int | None = None,
    now: datetime | None = None,
) -> JobSweepReport:
    effective_timeout = timeout_seconds if timeout_seconds and timeout_seconds > 0 else get_job_timeout_seconds()
    now_utc = now or utc_now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    query = db_session.query(job_model)
    if file_id is not None:
        query = query.filter_by(file_id=file_id)

    candidates = query.order_by(job_model.id.desc()).limit(500).all()
    scanned = 0
    timed_out_ids: list[int] = []

    for job in candidates:
        status = normalize_job_status(getattr(job, "status", None))
        if status not in (JOB_STATUS_PENDING, JOB_STATUS_RUNNING):
            continue

        scanned += 1
        signal_time = get_last_job_signal(logs_dir, job.id)
        if signal_time is None:
            signal_time = getattr(job, "started_at", None)
            if signal_time is None:
                continue

        if signal_time.tzinfo is None:
            signal_time = signal_time.replace(tzinfo=timezone.utc)

        age_seconds = (now_utc - signal_time).total_seconds()
        if age_seconds <= effective_timeout:
            continue

        message = f"Job timeout after {int(age_seconds)}s without heartbeat."
        result = mark_job_timeout(db_session, job_model, job.id, message, force=True)
        if result.ok:
            timed_out_ids.append(job.id)

    return JobSweepReport(scanned=scanned, timed_out=len(timed_out_ids), timed_out_ids=tuple(timed_out_ids))
