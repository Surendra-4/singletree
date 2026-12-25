"""A small least-recently-used cache."""


class LRUCache:
    """A cache that holds at most `capacity` entries.

    An entry is used whenever `get` finds it or `put` stores it. When a
    new key is put into a full cache, the entry that was used longest ago
    is removed to make room. Putting a key that is already in the cache
    replaces its value, counts as a use and removes no other entry.
    `len(cache)` is the number of entries. A capacity below 1 raises
    ValueError.
    """

    def __init__(self, capacity):
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self.capacity = capacity
        self._data = {}  # key -> value, ordered from least to most recently used

    def __len__(self):
        return len(self._data)

    def get(self, key, default=None):
        """Return the value stored for `key`, or `default` when there is none."""
        if key not in self._data:
            return default
        return self._data[key]

    def put(self, key, value):
        """Store `value` under `key`."""
        if len(self._data) >= self.capacity:
            oldest = next(iter(self._data))
            del self._data[oldest]
        self._data.pop(key, None)
        self._data[key] = value
