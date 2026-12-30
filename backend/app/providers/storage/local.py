"""Private file storage. Keys are random; user-supplied names never become paths."""
from __future__ import annotations

import re
import uuid
from pathlib import Path

from ...core.config import get_settings
from ...core.errors import NotFound

_KEY = re.compile(r"^[a-z]+/[0-9a-f]{32}$")


class LocalStorage:
    def __init__(self, root: Path | None = None):
        self.root = (root or get_settings().storage_dir).resolve()

    def path(self, key: str) -> Path:
        if not _KEY.match(key or ""):
            raise NotFound("File not found")
        return self.root / key

    def put(self, area: str, data: bytes) -> str:
        key = f"{area}/{uuid.uuid4().hex}"
        path = self.path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o600)
        return key

    def get(self, key: str) -> bytes:
        try:
            return self.path(key).read_bytes()
        except FileNotFoundError as exc:
            raise NotFound("The stored file is missing") from exc

    def delete(self, key: str | None) -> None:
        if key:
            self.path(key).unlink(missing_ok=True)


def storage() -> LocalStorage:
    return LocalStorage()
