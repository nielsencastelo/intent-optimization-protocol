"""SQLite store: each write, its revision bump and its log entry form one transaction."""
import re
import sqlite3
from contextlib import contextmanager
from typing import NamedTuple

from iop.errors import (
    BatchFailed,
    DuplicateFlight,
    FlightNotFound,
    InvalidFlight,
    SnapshotUnavailable,
)
from iop.intent import DESTINATIONS, YEAR_RANGE, is_int_in

MAX_SQLITE_INT = 2**63 - 1
PASSENGER = re.compile(r"[A-Z]+")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS flights (
        flight_id INTEGER PRIMARY KEY,
        passenger TEXT NOT NULL,
        destination TEXT NOT NULL,
        year INTEGER NOT NULL,
        cents INTEGER NOT NULL CHECK (cents >= 0),
        completed INTEGER NOT NULL CHECK (completed IN (0, 1))
    )""",
    """CREATE TABLE IF NOT EXISTS state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        revision INTEGER NOT NULL CHECK (revision >= 0),
        epoch TEXT NOT NULL
    )""",
    "INSERT OR IGNORE INTO state VALUES (1, 0, lower(hex(randomblob(16))))",
    # Before and after images. NULL images mean insertion or deletion.
    """CREATE TABLE IF NOT EXISTS changes (
        revision INTEGER PRIMARY KEY,
        flight_id INTEGER NOT NULL,
        old_passenger TEXT, old_destination TEXT, old_year INTEGER,
        old_cents INTEGER, old_completed INTEGER,
        new_passenger TEXT, new_destination TEXT, new_year INTEGER,
        new_cents INTEGER, new_completed INTEGER
    )""",
    # Partial and covering: completed flights only, already in grouping order.
    """CREATE INDEX IF NOT EXISTS flights_completed_spend
        ON flights (destination, year, passenger, cents) WHERE completed = 1""",
)

INSERT = "INSERT INTO flights VALUES (?, ?, ?, ?, ?, ?)"
UPDATE = """UPDATE flights
    SET passenger = ?, destination = ?, year = ?, cents = ?, completed = ?
    WHERE flight_id = ?"""
LOG = "INSERT INTO changes SELECT revision, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? FROM state"
NEW_EPOCH = "UPDATE state SET epoch = lower(hex(randomblob(16)))"
NO_IMAGE = (None,) * 5


class Snapshot(NamedTuple):
    db: sqlite3.Connection
    revision: int
    epoch: str  # identifies the history: equal revisions of different epochs do not match


def _check_cents(cents):
    if not is_int_in(cents, (0, MAX_SQLITE_INT)):
        raise InvalidFlight("cents must be a non-negative integer")


def _check_flight(row):
    if not isinstance(row, (list, tuple)) or len(row) != 6:
        raise InvalidFlight("a flight must have six columns")
    flight_id, passenger, destination, year, cents, completed = row
    if not is_int_in(flight_id, (1, MAX_SQLITE_INT)):
        raise InvalidFlight("flight_id must be a positive integer")
    if type(passenger) is not str or not PASSENGER.fullmatch(passenger):
        raise InvalidFlight("passenger must contain only uppercase ASCII letters")
    if destination not in DESTINATIONS:
        raise InvalidFlight("unknown destination")
    if not is_int_in(year, YEAR_RANGE):
        raise InvalidFlight("year out of range")
    _check_cents(cents)
    if type(completed) is not bool:
        raise InvalidFlight("completed must be a boolean")
    return tuple(row)


def _existing(before, flight_id):
    if before is None:
        raise FlightNotFound(f"flight {flight_id} does not exist")
    return before


class FlightStore:
    """One connection per instance. Concurrent readers must open their own instance.

    With track_changes=False, writes skip the log. Readers see the gap and recompute.
    """

    def __init__(self, path, track_changes=True):
        self._track_changes = track_changes
        self._in_batch = False
        self._batch_failed = False
        # isolation_level=None: transactions are opened explicitly below.
        self._db = sqlite3.connect(path, isolation_level=None)
        try:
            # WAL lets a reader keep its snapshot while another connection writes.
            self._db.execute("PRAGMA journal_mode = WAL")
            with self._transaction("IMMEDIATE"):
                for statement in SCHEMA:
                    self._db.execute(statement)
        except BaseException:
            self._db.close()
            raise

    def close(self):
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def _transaction(self, mode):
        self._db.execute(f"BEGIN {mode}")
        try:
            yield
            self._db.execute("COMMIT")
        except BaseException:
            # Some SQLite errors already roll the transaction back.
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise

    @contextmanager
    def snapshot(self):
        """Yield a Snapshot. Everything read in the block shares its revision.

        SQLite failures become SnapshotUnavailable: a partial answer is never returned.
        """
        try:
            with self._transaction("DEFERRED"):
                # The first read pins the transaction snapshot.
                state = self._db.execute("SELECT revision, epoch FROM state").fetchone()
                yield Snapshot(self._db, *state)
        except sqlite3.Error as error:
            raise SnapshotUnavailable(str(error)) from error

    def load(self, rows):
        """Atomic initial load at revision 0. Requires a store with no flights or history."""
        with self._transaction("IMMEDIATE"):
            revision = self._db.execute("SELECT revision FROM state").fetchone()[0]
            if revision or self._db.execute("SELECT 1 FROM flights LIMIT 1").fetchone():
                raise ValueError("the initial load requires an empty store at revision 0")
            try:
                self._db.executemany(INSERT, map(_check_flight, rows))
            except sqlite3.IntegrityError as error:
                raise DuplicateFlight("duplicate identifier in load") from error
            # The load keeps revision 0, so caches of the empty store must not match.
            self._db.execute(NEW_EPOCH)

    def insert(self, row):
        row = _check_flight(row)

        def after(before):
            if before is not None:
                raise DuplicateFlight(f"flight {row[0]} already exists")
            return row

        self._change(row[0], after)

    def cancel(self, flight_id):
        self._change(flight_id, lambda before: (*_existing(before, flight_id)[:5], 0))

    def correct_amount(self, flight_id, cents):
        _check_cents(cents)

        def after(before):
            before = _existing(before, flight_id)
            return (*before[:4], cents, before[5])

        self._change(flight_id, after)

    def replace(self, row):
        """Correct any column of an existing flight, including its passenger."""
        row = _check_flight(row)

        def after(before):
            _existing(before, row[0])
            return row

        self._change(row[0], after)

    def delete(self, flight_id):
        def after(before):
            _existing(before, flight_id)

        self._change(flight_id, after)

    @contextmanager
    def batch(self):
        """Commit several writes at once. Each one still gets its own revision and log entry.

        If any write fails, the whole batch is rolled back, even if the caller catches the
        error. Snapshots are unavailable on this instance until the batch ends.
        """
        if self._in_batch:
            raise ValueError("batches cannot be nested")
        with self._transaction("IMMEDIATE"):
            self._in_batch, self._batch_failed = True, False
            try:
                yield
            finally:
                self._in_batch = False
            if self._batch_failed:
                raise BatchFailed("a write in the batch failed; nothing was saved")

    @contextmanager
    def _write(self):
        if not self._in_batch:
            with self._transaction("IMMEDIATE"):
                yield
            return
        try:
            yield
        except BaseException:
            self._batch_failed = True
            raise

    def _change(self, flight_id, make_after):
        """Apply one write. `make_after` maps the old row to the new one (None deletes)."""
        if not is_int_in(flight_id, (1, MAX_SQLITE_INT)):
            raise InvalidFlight("flight_id must be a positive integer")
        with self._write():
            before = self._db.execute(
                "SELECT * FROM flights WHERE flight_id = ?", (flight_id,)
            ).fetchone()
            after = make_after(before)
            if after is None:
                self._db.execute("DELETE FROM flights WHERE flight_id = ?", (flight_id,))
            elif before is None:
                self._db.execute(INSERT, after)
            else:
                self._db.execute(UPDATE, (*after[1:], flight_id))
            self._db.execute("UPDATE state SET revision = revision + 1")
            if self._track_changes:
                old = before[1:] if before else NO_IMAGE
                new = after[1:] if after else NO_IMAGE
                self._db.execute(LOG, (flight_id, *old, *new))

    def prune_changes(self, through_revision):
        """Drop log entries up to a revision. Older cached states will be recomputed."""
        with self._transaction("IMMEDIATE"):
            self._db.execute("DELETE FROM changes WHERE revision <= ?", (through_revision,))

    def clone(self, path, track_changes=True):
        """Copy the current state into a new, empty database with its own epoch."""
        copy = FlightStore(path, track_changes)
        try:
            self._db.backup(copy._db)
            copy._db.execute("PRAGMA journal_mode = WAL")
            copy._db.execute(NEW_EPOCH)
        except BaseException:
            copy.close()
            raise
        return copy
