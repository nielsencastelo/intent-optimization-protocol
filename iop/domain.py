"""A domain names the columns of one record type. The query shape is always the same.

Names go into the SQL text, so domains must be defined in code, never by a client.
"""
from dataclasses import dataclass
from functools import cached_property


@dataclass(frozen=True)
class Domain:
    record: str  # one row, for error messages
    table: str
    key: str
    group: str  # column that the answer ranks
    segment: str  # column filtered by one of `segments`
    segments: tuple
    period: str  # column filtered by an integer in `period_range`
    period_range: tuple
    flag: str  # only rows with this flag set are counted
    metric: str

    @property
    def index(self):
        return f"{self.table}_{self.metric}"

    @cached_property
    def schema(self):
        return (
            f"""CREATE TABLE IF NOT EXISTS {self.table} (
                {self.key} INTEGER PRIMARY KEY,
                {self.group} TEXT NOT NULL,
                {self.segment} TEXT NOT NULL,
                {self.period} INTEGER NOT NULL,
                cents INTEGER NOT NULL CHECK (cents >= 0),
                {self.flag} INTEGER NOT NULL CHECK ({self.flag} IN (0, 1))
            )""",
            # Before and after images. NULL images mean insertion or deletion.
            f"""CREATE TABLE IF NOT EXISTS changes (
                revision INTEGER PRIMARY KEY,
                {self.key} INTEGER NOT NULL,
                old_{self.group} TEXT, old_{self.segment} TEXT, old_{self.period} INTEGER,
                old_cents INTEGER, old_{self.flag} INTEGER,
                new_{self.group} TEXT, new_{self.segment} TEXT, new_{self.period} INTEGER,
                new_cents INTEGER, new_{self.flag} INTEGER
            )""",
            # Partial and covering: flagged rows only, already in grouping order.
            f"""CREATE INDEX IF NOT EXISTS {self.index}
                ON {self.table} ({self.segment}, {self.period}, {self.group}, cents)
                WHERE {self.flag} = 1""",
        )

    @cached_property
    def insert_sql(self):
        return f"INSERT INTO {self.table} VALUES (?, ?, ?, ?, ?, ?)"

    @cached_property
    def update_sql(self):
        return f"""UPDATE {self.table}
            SET {self.group} = ?, {self.segment} = ?, {self.period} = ?, cents = ?, {self.flag} = ?
            WHERE {self.key} = ?"""

    @cached_property
    def _source(self):
        # The flag must be a literal for SQLite to use the partial index.
        return f"""FROM {self.table}
            WHERE {self.flag} = 1 AND {self.segment} = ? AND {self.period} = ?"""

    @cached_property
    def full_sql(self):
        """The complete answer. Parameters: segment, period, count_gt, limit."""
        return f"""SELECT {self.group}, COUNT(*), SUM(cents) {self._source}
            GROUP BY {self.group}
            HAVING COUNT(*) > ?
            ORDER BY SUM(cents) DESC, {self.group} ASC
            LIMIT ?"""

    @cached_property
    def groups_sql(self):
        """Every group. Parameters: segment, period."""
        return f"""SELECT {self.group}, COUNT(*), SUM(cents) {self._source}
            GROUP BY {self.group}"""

    @cached_property
    def group_sql(self):
        """One group. Parameters: segment, period, group."""
        return f"SELECT COUNT(*), SUM(cents) {self._source} AND {self.group} = ?"

    @cached_property
    def affected_sql(self):
        """Groups that counted before or after each logged change, with repetitions.

        Parameters: revision, segment, period, for the old and then for the new images.
        """
        return " UNION ALL ".join(
            f"""SELECT {image}_{self.group} FROM changes
                WHERE revision > ? AND {image}_{self.flag} = 1
                AND {image}_{self.segment} = ? AND {image}_{self.period} = ?"""
            for image in ("old", "new")
        )


FLIGHTS = Domain(
    record="flight",
    table="flights",
    key="flight_id",
    group="passenger",
    segment="destination",
    segments=("LON", "PAR", "DUB"),
    period="year",
    period_range=(2000, 2100),
    flag="completed",
    metric="completed_spend",
)
ORDERS = Domain(
    record="order",
    table="orders",
    key="order_id",
    group="product",
    segment="region",
    segments=("NORTH", "SOUTH", "EAST", "WEST"),
    period="year",
    period_range=(2000, 2100),
    flag="paid",
    metric="paid_revenue",
)
