"""Best-effort persistent metadata cache."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any


SCHEMA_VERSION = 1


def default_cache_directory() -> Path:
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Caches"
    else:
        root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return root / "qgisprocess"


def fingerprint(value: Any) -> str:
    content = json.dumps(value, sort_keys=True).encode("utf-8")
    return hashlib.sha256(content).hexdigest()


class Cache:
    def __init__(self, path: Path | None) -> None:
        self.path = path

    def read(self, section: str, key: Any) -> dict[str, Any] | None:
        if self.path is None:
            return None
        path = self._file(section, key)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def write(self, section: str, key: Any, data: dict[str, Any]) -> None:
        if self.path is None:
            return
        path = self._file(section, key)
        temp_path = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False,
            ) as stream:
                temp_path = Path(stream.name)
                json.dump(data, stream, ensure_ascii=False)
            os.replace(temp_path, path)
        except OSError:
            pass
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _file(self, section: str, key: Any) -> Path:
        assert self.path is not None
        return self.path / section / (fingerprint([SCHEMA_VERSION, key]) + ".json")
