"""In-memory cached states, bounded and safe to share between threads."""
from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock


@dataclass(frozen=True)
class Entry:
    """Treat as immutable: a repair builds a new entry instead of changing this one."""

    epoch: str
    revision: int
    rows: tuple
    groups: dict | None  # group -> (count, total), including groups below the cutoff
    group_count: int | None = None  # last known number of groups, kept without them
    after_large_change: bool = False  # the last relevant change exceeded the threshold


class StateCache:
    def __init__(self, max_entries=128):
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        self._max_entries = max_entries
        self._entries = OrderedDict()
        self._lock = Lock()

    def get(self, key):
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
            return self._entries.get(key)

    def publish(self, key, entry):
        """Store the entry unless a newer revision of the same history is present."""
        with self._lock:
            current = self._entries.get(key)
            if current and current.epoch == entry.epoch and current.revision > entry.revision:
                return False
            self._entries[key] = entry
            self._entries.move_to_end(key)
            if len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
            return True
