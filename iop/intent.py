"""Strict intent validation, as defined in docs/contract.md."""
from dataclasses import dataclass

from iop.domain import FLIGHTS
from iop.errors import InvalidIntent

COUNT_GT_RANGE = (0, 1_000_000)
LIMIT_RANGE = (1, 100)


def is_int_in(value, bounds):
    """`type is int` rejects bool, which is a subclass of int in Python."""
    return type(value) is int and bounds[0] <= value <= bounds[1]


@dataclass(frozen=True)
class Intent:
    """A validated intent. Build it with `parse_intent`."""

    metric: str
    segment: str
    period: int
    count_gt: int
    limit: int


def intent_fields(domain):
    return frozenset(
        ("version", "metric", domain.segment, domain.period, "count_gt", "limit", "freshness")
    )


def parse_intent(raw, domain=FLIGHTS):
    if type(raw) is not dict:
        raise InvalidIntent("the intent must be an object")
    expected = intent_fields(domain)
    if raw.keys() != expected:
        missing = sorted(expected - raw.keys())
        extra = sorted(map(repr, raw.keys() - expected))
        raise InvalidIntent(f"missing fields: {missing}; unexpected fields: {extra}")

    valid = {
        "version": is_int_in(raw["version"], (1, 1)),
        "metric": raw["metric"] == domain.metric,
        domain.segment: raw[domain.segment] in domain.segments,
        domain.period: is_int_in(raw[domain.period], domain.period_range),
        "count_gt": is_int_in(raw["count_gt"], COUNT_GT_RANGE),
        "limit": is_int_in(raw["limit"], LIMIT_RANGE),
        "freshness": raw["freshness"] == "exact",
    }
    invalid = [name for name, ok in valid.items() if not ok]
    if invalid:
        raise InvalidIntent(f"invalid values in: {invalid}")
    return Intent(
        metric=raw["metric"],
        segment=raw[domain.segment],
        period=raw[domain.period],
        count_gt=raw["count_gt"],
        limit=raw["limit"],
    )
