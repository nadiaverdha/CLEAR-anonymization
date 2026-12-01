"""Thread-safe JSON cache with SHA-256 keys."""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any


class CacheManager:
    """Thread-safe append-only JSONL cache with SHA-256 keys."""

    def __init__(self, file_path: str | Path):
        self.path = Path(file_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {}
        if self.path.exists():
            for line in self.path.read_text("utf-8").splitlines():
                try:
                    entry = json.loads(line)
                    self._data[entry["key"]] = entry["value"]
                except (json.JSONDecodeError, KeyError):
                    pass

    @staticmethod
    def _hash(*parts: str) -> str:
        return hashlib.sha256("||".join(parts).encode()).hexdigest()

    def get(self, key: str) -> Any | None:
        with self._lock:
            return self._data.get(key)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = value
            entry = {"key": key, "value": value}
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
