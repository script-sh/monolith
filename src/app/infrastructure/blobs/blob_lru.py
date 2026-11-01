from __future__ import annotations

from collections import OrderedDict


class BlobLru:
    def __init__(self, capacity_bytes: int) -> None:
        self._capacity = capacity_bytes
        self._largest = capacity_bytes // 8
        self._entries: OrderedDict[str, bytes] = OrderedDict()
        self._size = 0

    @property
    def size(self) -> int:
        return self._size

    def get(self, digest: str) -> bytes | None:
        data = self._entries.get(digest)
        if data is not None:
            self._entries.move_to_end(digest)
        return data

    def put(self, digest: str, data: bytes) -> None:
        if len(data) > self._largest or digest in self._entries:
            return
        self._entries[digest] = data
        self._size += len(data)
        while self._size > self._capacity:
            _, evicted = self._entries.popitem(last=False)
            self._size -= len(evicted)
