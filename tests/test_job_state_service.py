from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.services.shared.job_state_service import (
    JOB_STATUS_PENDING,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    can_transition_status,
    create_job,
    mark_job_succeeded,
    normalize_job_status,
    sweep_stale_jobs,
)


class _Field:
    def desc(self):
        return self


class FakeJobModel:
    id = _Field()

    def __init__(self, file_id, status, started_at):
        self.id = None
        self.file_id = file_id
        self.status = status
        self.started_at = started_at
        self.finished_at = None
        self.error_message = None


class FakeQuery:
    def __init__(self, jobs):
        self._jobs = jobs
        self._file_id = None
        self._limit = None

    def filter_by(self, **kwargs):
        if "file_id" in kwargs:
            self._file_id = kwargs["file_id"]
        return self

    def order_by(self, *_args):
        return self

    def limit(self, n):
        self._limit = n
        return self

    def all(self):
        items = self._jobs
        if self._file_id is not None:
            items = [j for j in items if j.file_id == self._file_id]
        if self._limit is not None:
            items = items[: self._limit]
        return items

    def get(self, job_id):
        for item in self._jobs:
            if item.id == job_id:
                return item
        return None


class FakeSession:
    def __init__(self):
        self.jobs = []
        self._next_id = 1
        self.commits = 0

    def add(self, job):
        if job.id is None:
            job.id = self._next_id
            self._next_id += 1
        self.jobs.append(job)

    def query(self, _model):
        return FakeQuery(self.jobs)

    def commit(self):
        self.commits += 1


def test_normalize_job_status_aliases():
    assert normalize_job_status("success") == "SUCCEEDED"
    assert normalize_job_status("completed") == "SUCCEEDED"
    assert normalize_job_status("running") == "RUNNING"


def test_transition_rules_block_terminal_backflow():
    assert can_transition_status(JOB_STATUS_PENDING, JOB_STATUS_RUNNING) is True
    assert can_transition_status(JOB_STATUS_SUCCEEDED, JOB_STATUS_RUNNING) is False


def test_sweep_stale_jobs_marks_timeout(tmp_path):
    session = FakeSession()
    old_start = datetime.now(timezone.utc) - timedelta(seconds=3600)
    running_job = FakeJobModel(file_id=1, status=JOB_STATUS_RUNNING, started_at=old_start)
    session.add(running_job)

    report = sweep_stale_jobs(
        session,
        FakeJobModel,
        logs_dir=str(tmp_path),
        timeout_seconds=60,
        file_id=1,
    )

    assert report.timed_out == 1
    assert running_job.status == "TIMEOUT"
    assert running_job.finished_at is not None
    assert "timeout" in (running_job.error_message or "").lower()


def test_create_and_mark_succeeded():
    session = FakeSession()
    job = create_job(session, FakeJobModel, 42, initial_status=JOB_STATUS_PENDING)
    result = mark_job_succeeded(session, FakeJobModel, job.id, force=True)

    assert result.ok is True
    assert job.status == JOB_STATUS_SUCCEEDED
    assert job.finished_at is not None
