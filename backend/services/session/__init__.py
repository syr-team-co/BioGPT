from backend.services.session.domain import (
    SessionAuthorizationError,
    SessionIdempotencyConflictError,
    SessionNotFoundError,
    SessionTransitionError,
    SessionVersionConflictError,
)
from backend.services.session.project_session_store import ProjectSessionStore
from backend.services.session.session_engine import SessionEngine, session_engine
from backend.services.session.specialist_chat_run_service import (
    SpecialistChatRunService,
    specialist_chat_run_service,
)

_RECOVERY_EXPORTS = {
    "ProjectRecoveryAuthorizationError",
    "ProjectRecoveryConflictError",
    "ProjectRecoveryDispatchError",
    "ProjectSessionRecoveryService",
    "project_session_recovery_service",
}


def __getattr__(name: str):
    """Load Gateway-dependent recovery services only when explicitly requested.

    Session's core domain is also consumed while Specialist System is being
    constructed. Keeping the recovery facade lazy prevents that bootstrap path
    from eagerly importing Gateway and looping back into Specialist System.
    """
    if name not in _RECOVERY_EXPORTS:
        raise AttributeError(name)
    from backend.services.session import project_recovery_service

    return getattr(project_recovery_service, name)

__all__ = [
    "ProjectRecoveryAuthorizationError",
    "ProjectRecoveryConflictError",
    "ProjectRecoveryDispatchError",
    "ProjectSessionRecoveryService",
    "project_session_recovery_service",
    "ProjectSessionStore",
    "SessionAuthorizationError",
    "SessionEngine",
    "SessionIdempotencyConflictError",
    "SessionNotFoundError",
    "SessionTransitionError",
    "SessionVersionConflictError",
    "session_engine",
    "SpecialistChatRunService",
    "specialist_chat_run_service",
]
