import os
import stat
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import anyio
from fastapi.responses import FileResponse
from starlette.types import Receive, Scope, Send

from app.services.object_store import InvalidObjectKey, split_object_key


class _OpenPhotoResponse(FileResponse):
    """Stream the file version whose size and validators we advertised."""

    def __init__(self, path: Path, media_type: str, headers: Mapping[str, str]) -> None:
        file = path.open("rb")
        try:
            metadata = os.fstat(file.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise FileNotFoundError(path)
            super().__init__(path, stat_result=metadata, media_type=media_type, headers=headers)
            self._photo = anyio.wrap_file(file)
        except BaseException:
            file.close()
            raise

    @asynccontextmanager
    async def _open_file(self) -> AsyncIterator[anyio.AsyncFile[bytes]]:
        # Starlette uses this hook for both full downloads and range requests.
        yield self._photo

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # pathsend would reopen the name after a thumbnail could have been replaced.
        extensions = dict(scope.get("extensions", {}))
        extensions.pop("http.response.pathsend", None)
        try:
            await super().__call__({**scope, "extensions": extensions}, receive, send)
        finally:
            # HEAD, invalid ranges and disconnects may bypass _open_file entirely.
            with anyio.CancelScope(shield=True):
                await self._photo.aclose()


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
        return _OpenPhotoResponse(self._path(key), media_type, headers)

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
