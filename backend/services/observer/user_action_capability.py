from __future__ import annotations

import hashlib
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

REVIEW_CAPABILITY_HEADER = "X-Observer-User-Action-Capability"
REVIEW_SESSION_COOKIE = "syrbiogpt_observer_user_session"


class ObserverUserActionAuthorizationError(RuntimeError):
    """Raised when a local UI user-action capability cannot be verified."""


@dataclass(frozen=True)
class IssuedReviewCapability:
    token: str
    expires_at_unix: int

    def to_dict(self) -> dict[str, object]:
        return {
            "token": self.token,
            "header_name": REVIEW_CAPABILITY_HEADER,
            "expires_at_unix": self.expires_at_unix,
            "single_use": True,
            "security_model": "local_single_user_same_origin_ui",
        }


@dataclass(frozen=True)
class _CapabilityRecord:
    session_digest: str
    project_digest: str
    specialist_instance_id: str
    milestone_id: str
    expected_map_version: int
    action: str
    expires_at_unix: int


class ObserverUserActionCapabilityManager:
    """Issue and atomically consume local-browser milestone review capabilities.

    This is deliberately a small CSRF/capability boundary for the current
    single-user local UI.  It is not account authentication.  The opaque token
    is kept only in backend memory and is bound to an HttpOnly SameSite cookie,
    one Project Map version, one milestone and one action.  Observer state and
    Gateway/Specialist context never contain these capabilities.

    A deployment with multiple backend processes must replace this in-memory
    registry with a shared trusted store.  A deployment that needs user-level
    identity must add real authentication at the reverse proxy/application
    boundary instead of treating the derived session actor as an account.
    """

    def __init__(self, *, ttl_seconds: int = 10 * 60, max_entries: int = 10_000):
        self.ttl_seconds = max(30, int(ttl_seconds))
        self.max_entries = max(100, int(max_entries))
        self._records: dict[str, _CapabilityRecord] = {}
        self._lock = threading.RLock()

    @staticmethod
    def new_browser_session_id() -> str:
        return secrets.token_urlsafe(32)

    @staticmethod
    def valid_browser_session_id(value: str | None) -> bool:
        candidate = str(value or "").strip()
        if not 32 <= len(candidate) <= 128:
            return False
        return all(character.isalnum() or character in "-_" for character in candidate)

    @staticmethod
    def actor_id_for_session(session_id: str) -> str:
        digest = hashlib.sha256(str(session_id).encode("utf-8")).hexdigest()[:20]
        return f"user-session:{digest}"

    @staticmethod
    def _session_digest(session_id: str) -> str:
        return hashlib.sha256(str(session_id).encode("utf-8")).hexdigest()

    @staticmethod
    def _project_digest(project_path: str) -> str:
        canonical = str(Path(project_path).expanduser().resolve())
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _token_digest(token: str) -> str:
        return hashlib.sha256(str(token).encode("utf-8")).hexdigest()

    def _purge_locked(self, now: int) -> None:
        expired = [
            token_digest
            for token_digest, record in self._records.items()
            if record.expires_at_unix <= now
        ]
        for token_digest in expired:
            self._records.pop(token_digest, None)
        overflow = len(self._records) - self.max_entries
        if overflow > 0:
            oldest = sorted(
                self._records.items(),
                key=lambda item: item[1].expires_at_unix,
            )[:overflow]
            for token_digest, _record in oldest:
                self._records.pop(token_digest, None)

    def issue(
        self,
        *,
        browser_session_id: str,
        project_path: str,
        specialist_instance_id: str,
        milestone_id: str,
        expected_map_version: int,
        action: str,
    ) -> IssuedReviewCapability:
        if not self.valid_browser_session_id(browser_session_id):
            raise ObserverUserActionAuthorizationError(
                "A valid local UI browser session is required"
            )
        clean_action = str(action or "").strip().lower()
        if clean_action not in {"accept", "reject"}:
            raise ValueError("Review capability action must be accept or reject")
        clean_milestone_id = str(milestone_id or "").strip()
        if not clean_milestone_id:
            raise ValueError("milestone_id is required")
        now = int(time.time())
        expires_at = now + self.ttl_seconds
        token = secrets.token_urlsafe(32)
        record = _CapabilityRecord(
            session_digest=self._session_digest(browser_session_id),
            project_digest=self._project_digest(project_path),
            specialist_instance_id=str(specialist_instance_id or "").strip(),
            milestone_id=clean_milestone_id,
            expected_map_version=int(expected_map_version),
            action=clean_action,
            expires_at_unix=expires_at,
        )
        with self._lock:
            self._purge_locked(now)
            self._records[self._token_digest(token)] = record
        return IssuedReviewCapability(token=token, expires_at_unix=expires_at)

    def consume(
        self,
        *,
        token: str,
        browser_session_id: str,
        project_path: str,
        specialist_instance_id: str,
        milestone_id: str,
        expected_map_version: int,
        action: str,
    ) -> str:
        clean_token = str(token or "").strip()
        if not clean_token or not self.valid_browser_session_id(browser_session_id):
            raise ObserverUserActionAuthorizationError(
                "A valid one-time milestone review capability is required"
            )
        now = int(time.time())
        with self._lock:
            self._purge_locked(now)
            # Pop first so every validation attempt consumes this opaque token.
            record = self._records.pop(self._token_digest(clean_token), None)
        if record is None or record.expires_at_unix <= now:
            raise ObserverUserActionAuthorizationError(
                "Milestone review capability is invalid, expired, or already used"
            )
        expected = _CapabilityRecord(
            session_digest=self._session_digest(browser_session_id),
            project_digest=self._project_digest(project_path),
            specialist_instance_id=str(specialist_instance_id or "").strip(),
            milestone_id=str(milestone_id or "").strip(),
            expected_map_version=int(expected_map_version),
            action=str(action or "").strip().lower(),
            expires_at_unix=record.expires_at_unix,
        )
        if record != expected:
            raise ObserverUserActionAuthorizationError(
                "Milestone review capability does not match this exact review action"
            )
        return self.actor_id_for_session(browser_session_id)


observer_user_action_capabilities = ObserverUserActionCapabilityManager()
