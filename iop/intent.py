"""Strict intent validation, as defined in docs/contract.md."""
from dataclasses import dataclass, fields

from iop.errors import InvalidIntent

DESTINATIONS = ("LON", "PAR", "DUB")
YEAR_RANGE = (2000, 2100)
COUNT_GT_RANGE = (0, 1_000_000)
LIMIT_RANGE = (1, 100)


def is_int_in(value, bounds):
    """`type is int` rejects bool, which is a subclass of int in Python."""
    return type(value) is int and bounds[0] <= value <= bounds[1]


@dataclass(frozen=True)
class Intent:
    """A validated intent. Build it with `parse_intent`."""

    version: int
    metric: str
    destination: str
    year: int
    count_gt: int
    limit: int
    freshness: str


FIELDS = frozenset(field.name for field in fields(Intent))


def parse_intent(raw):
    if type(raw) is not dict:
        raise InvalidIntent("the intent must be an object")
    if raw.keys() != FIELDS:
        missing = sorted(FIELDS - raw.keys())
        extra = sorted(map(repr, raw.keys() - FIELDS))
        raise InvalidIntent(f"missing fields: {missing}; unexpected fields: {extra}")

    valid = {
        "version": is_int_in(raw["version"], (1, 1)),
        "metric": raw["metric"] == "completed_spend",
        "destination": raw["destination"] in DESTINATIONS,
        "year": is_int_in(raw["year"], YEAR_RANGE),
        "count_gt": is_int_in(raw["count_gt"], COUNT_GT_RANGE),
        "limit": is_int_in(raw["limit"], LIMIT_RANGE),
        "freshness": raw["freshness"] == "exact",
    }
    invalid = [name for name, ok in valid.items() if not ok]
    if invalid:
        raise InvalidIntent(f"invalid values in: {invalid}")
    return Intent(**raw)
