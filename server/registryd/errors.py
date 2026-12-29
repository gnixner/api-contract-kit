"""Typed errors shared by the publish engine, admin CLI and (later) the HTTP layer.

Every error carries a stable machine-readable code and an HTTP status hint so the
phase-B API can map them without re-classifying. Business rules stay here, not in
transport code.
"""
import json


class EngineError(Exception):
    """Base class: message is human readable, code is contract stable."""

    status = 500
    code = "internal"

    def __init__(self, message, code=None, status=None):
        super().__init__(message)
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status

    def body(self):
        return json.dumps({"error": {"code": self.code, "message": str(self)}},
                          ensure_ascii=False)


class Unauthorized(EngineError):
    status = 401
    code = "unauthorized"


class Forbidden(EngineError):
    status = 403
    code = "forbidden"


class NotFound(EngineError):
    status = 404
    code = "not_found"


class Gone(EngineError):
    """A once-published ID or package that has been deleted."""
    status = 410
    code = "gone"


class Conflict(EngineError):
    """Invariant violation: immutable version reused, ID reserved, ..."""
    status = 409
    code = "conflict"


class StateConflict(Conflict):
    code = "state_conflict"


class IdempotencyConflict(Conflict):
    code = "idempotency_conflict"


class ValidationFailed(EngineError):
    status = 422
    code = "validation_failed"


class PayloadTooLarge(EngineError):
    status = 413
    code = "payload_too_large"


class Unavailable(EngineError):
    """Volume busy, or startup recovery failed: refuse work, never guess."""
    status = 503
    code = "unavailable"


class RecoveryFailed(Unavailable):
    code = "recovery_failed"
