"""Zwischenspeicher fuer Bilddaten mit Obergrenze (aelteste Eintraege fliegen raus)."""

from __future__ import annotations

from collections import OrderedDict

DEFAULT_LIMIT = 128 * 1024 * 1024


class ByteCache:
    """Begrenzt die Summe der gehaltenen Bytes statt der Zahl der Eintraege."""

    def __init__(self, limit: int = DEFAULT_LIMIT) -> None:
        self._limit = limit
        self._size = 0
        self._items: OrderedDict[str, bytes] = OrderedDict()

    def __len__(self) -> int:
        return len(self._items)

    def __setitem__(self, key: str, data: bytes) -> None:
        self._size += len(data) - len(self._items.pop(key, b""))
        self._items[key] = data
        while self._size > self._limit:
            _, dropped = self._items.popitem(last=False)
            self._size -= len(dropped)

    def get(self, key: str) -> bytes | None:
        data = self._items.get(key)
        if data is not None:
            self._items.move_to_end(key)
        return data

    def clear(self) -> None:
        self._items.clear()
        self._size = 0
