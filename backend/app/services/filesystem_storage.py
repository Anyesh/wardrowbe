import os
from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4

from fastapi.responses import FileResponse

from app.services.object_store import InvalidObjectKey, split_object_key


class FileSystemStorage:
    """Store objects beneath a local directory."""

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = self._root.joinpath(*split_object_key(key))
        if not path.resolve().is_relative_to(self._root):
            raise InvalidObjectKey(key)
        return path

    def read(self, key: str) -> bytes:
        """Read an object's contents."""
        return self._path(key).read_bytes()

    def get_response(
        self,
        key: str,
        *,
        request_headers: Mapping[str, str],
        media_type: str,
        headers: Mapping[str, str],
    ) -> FileResponse:
        """Let Starlette stream the file and handle request ranges and validators."""
        path = self._path(key)
        if not path.is_file():
            raise FileNotFoundError(key)
        # Starlette derives the validators and length from the file it opens for streaming.
        return FileResponse(path, media_type=media_type, headers=headers)

    def write(self, key: str, data: bytes) -> None:
        """Atomically publish or replace an object."""
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{uuid4().hex}.tmp")
        file = temporary.open("xb")
        try:
            with file:
                file.write(data)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def delete(self, key: str) -> None:
        """Delete an object if it exists."""
        self._path(key).unlink(missing_ok=True)
