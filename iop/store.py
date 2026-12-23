"""SQLite store: each write, its revision bump and its log entry form one transaction."""
import re
import sqlite3
from contextlib import contextmanager
from typing import NamedTuple

from iop.errors import (
    BatchFailed,
    DuplicateRecord,
    RecordNotFound,
    InvalidRecord,
    SnapshotUnavailable,
)
from iop.domain import FLIGHTS, ORDERS
from iop.intent import is_int_in

MAX_SQLITE_INT = 2**63 - 1
GROUP_NAME = re.compile(r"[A-Z]+")

STATE_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        revision INTEGER NOT NULL CHECK (revision >= 0),
        epoch TEXT NOT NULL
    )""",
    "INSERT OR IGNORE INTO state VALUES (1, 0, lower(hex(randomblob(16))))",
)
LOG = "INSERT INTO changes SELECT revision, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? FROM state"
NEW_EPOCH = "UPDATE state SET epoch = lower(hex(randomblob(16)))"
NO_IMAGE = (None,) * 5


class Snapshot(NamedTuple):
    db: sqlite3.Connection
    revision: int
    epoch: str  # identifies the history: equal revisions of different epochs do not match


def _check_cents(cents):
    if not is_int_in(cents, (0, MAX_SQLITE_INT)):
        raise InvalidRecord("cents must be a non-negative integer")


class Store:
    """Records of one domain. One connection per instance.

    Concurrent readers must open their own instance. With track_changes=False, writes skip
    the log. Readers see the gap and recompute.
    """

    def __init__(self, path, domain, track_changes=True):
        self.domain = domain
        self._track_changes = track_changes
        self._in_batch = False
        self._batch_failed = False
        # isolation_level=None: transactions are opened explicitly below.
        self._db = sqlite3.connect(path, isolation_level=None)
        try:
            # WAL lets a reader keep its snapshot while another connection writes.
            self._db.execute("PRAGMA journal_mode = WAL")
            with self._transaction("IMMEDIATE"):
                for statement in (*STATE_SCHEMA, *domain.schema):
                    self._db.execute(statement)
                # Two domains in one file would share revisions and log columns.
                columns = {row[1] for row in self._db.execute("PRAGMA table_info(changes)")}
                if f"old_{domain.group}" not in columns:
                    raise ValueError("the database belongs to another domain")
        except BaseException:
            self._db.close()
            raise

    def _check_key(self, key):
        if not is_int_in(key, (1, MAX_SQLITE_INT)):
            raise InvalidRecord(f"{self.domain.key} must be a positive integer")

    def _check_record(self, row):
        domain = self.domain
        if not isinstance(row, (list, tuple)) or len(row) != 6:
            raise InvalidRecord(f"a {domain.record} must have six columns")
        key, group, segment, period, cents, flag = row
        self._check_key(key)
        if type(group) is not str or not GROUP_NAME.fullmatch(group):
            raise InvalidRecord(f"{domain.group} must contain only uppercase ASCII letters")
        if segment not in domain.segments:
            raise InvalidRecord(f"unknown {domain.segment}")
        if not is_int_in(period, domain.period_range):
            raise InvalidRecord(f"{domain.period} out of range")
        _check_cents(cents)
        if type(flag) is not bool:
            raise InvalidRecord(f"{domain.flag} must be a boolean")
        return tuple(row)

    def _existing(self, before, key):
        if before is None:
            raise RecordNotFound(f"{self.domain.record} {key} does not exist")
        return before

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
        """Atomic initial load at revision 0. Requires a store with no records or history."""
        with self._transaction("IMMEDIATE"):
            revision = self._db.execute("SELECT revision FROM state").fetchone()[0]
            if revision or self._db.execute(f"SELECT 1 FROM {self.domain.table} LIMIT 1").fetchone():
                raise ValueError("the initial load requires an empty store at revision 0")
            try:
                self._db.executemany(self.domain.insert_sql, map(self._check_record, rows))
            except sqlite3.IntegrityError as error:
                raise DuplicateRecord("duplicate identifier in load") from error
            # The load keeps revision 0, so caches of the empty store must not match.
            self._db.execute(NEW_EPOCH)

    def insert(self, row):
        row = self._check_record(row)

        def after(before):
            if before is not None:
                raise DuplicateRecord(f"{self.domain.record} {row[0]} already exists")
            return row

        self._change(row[0], after)

    def cancel(self, key):
        self._change(key, lambda before: (*self._existing(before, key)[:5], 0))

    def correct_amount(self, key, cents):
        _check_cents(cents)

        def after(before):
            before = self._existing(before, key)
            return (*before[:4], cents, before[5])

        self._change(key, after)

    def replace(self, row):
        """Correct any column of an existing record, including its group."""
        row = self._check_record(row)

        def after(before):
            self._existing(before, row[0])
            return row

        self._change(row[0], after)

    def delete(self, key):
        def after(before):
            self._existing(before, key)

        self._change(key, after)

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

    def _change(self, key, make_after):
        """Apply one write. `make_after` maps the old row to the new one (None deletes)."""
        domain = self.domain
        self._check_key(key)
        with self._write():
            before = self._db.execute(
                f"SELECT * FROM {domain.table} WHERE {domain.key} = ?", (key,)
            ).fetchone()
            after = make_after(before)
            if after is None:
                self._db.execute(f"DELETE FROM {domain.table} WHERE {domain.key} = ?", (key,))
            elif before is None:
                self._db.execute(domain.insert_sql, after)
            else:
                self._db.execute(domain.update_sql, (*after[1:], key))
            self._db.execute("UPDATE state SET revision = revision + 1")
            if self._track_changes:
                old = before[1:] if before else NO_IMAGE
                new = after[1:] if after else NO_IMAGE
                self._db.execute(LOG, (key, *old, *new))

    def prune_changes(self, through_revision):
        """Drop log entries up to a revision. Older cached states will be recomputed."""
        with self._transaction("IMMEDIATE"):
            self._db.execute("DELETE FROM changes WHERE revision <= ?", (through_revision,))

    def clone(self, path, track_changes=True):
        """Copy the current state into a new, empty database with its own epoch."""
        copy = Store(path, self.domain, track_changes)
        try:
            self._db.backup(copy._db)
            copy._db.execute("PRAGMA journal_mode = WAL")
            copy._db.execute(NEW_EPOCH)
        except BaseException:
            copy.close()
            raise
        return copy


class FlightStore(Store):
    def __init__(self, path, track_changes=True):
        super().__init__(path, FLIGHTS, track_changes)


class OrderStore(Store):
    def __init__(self, path, track_changes=True):
        super().__init__(path, ORDERS, track_changes)
