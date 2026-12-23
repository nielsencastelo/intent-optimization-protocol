"""Explicit contract errors. `code` is the stable identifier exposed to clients."""


class IopError(Exception):
    code = "internal_error"


class InvalidIntent(IopError):
    code = "invalid_intent"


class SnapshotUnavailable(IopError):
    code = "snapshot_unavailable"


class InvalidRecord(IopError):
    code = "invalid_record"


class DuplicateRecord(IopError):
    code = "duplicate_record"


class RecordNotFound(IopError):
    code = "record_not_found"


class Unauthorized(IopError):
    code = "unauthorized"


class BatchFailed(IopError):
    code = "batch_failed"
