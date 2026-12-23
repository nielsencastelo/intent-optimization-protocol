"""Explicit contract errors. `code` is the stable identifier exposed to clients."""


class IopError(Exception):
    code = "internal_error"


class InvalidIntent(IopError):
    code = "invalid_intent"


class SnapshotUnavailable(IopError):
    code = "snapshot_unavailable"


class InvalidFlight(IopError):
    code = "invalid_flight"


class DuplicateFlight(IopError):
    code = "duplicate_flight"


class FlightNotFound(IopError):
    code = "flight_not_found"


class Unauthorized(IopError):
    code = "unauthorized"


class BatchFailed(IopError):
    code = "batch_failed"
