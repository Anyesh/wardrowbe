from collections.abc import Mapping
from typing import Protocol

from fastapi.responses import Response

from app.config import get_settings


class InvalidObjectKey(ValueError):
    """The key cannot name an object in this store."""


def split_object_key(key: str) -> list[str]:
    """Validate a relative storage key before using it on disk or in a bucket."""
    parts = key.split("/")
    if any(part in ("", ".", "..") for part in parts) or any(
        char in key for char in ("\\", ":", "\x00")
    ):
        raise InvalidObjectKey(key)
    return parts


class ObjectStore(Protocol):
    """Store bytes by relative, slash-delimited key. Report I/O failures as OSError."""

    def read(self, key: str) -> bytes:
        """Return the object or raise FileNotFoundError if it is missing."""
        ...

    def get_response(
        self,
        key: str,
        *,
        request_headers: Mapping[str, str],
        media_type: str,
        headers: Mapping[str, str],
    ) -> Response:
        """Serve an object with its metadata, honoring range requests when supported.

        Raise FileNotFoundError if the object is missing. Request headers allow
        remote stores to pass conditions and ranges to their storage provider.
        """
        ...

    def write(self, key: str, data: bytes) -> None:
        """Store or replace the bytes at a key."""
        ...

    def delete(self, key: str) -> None:
        """Remove the object if it exists."""
        ...


def get_object_store() -> ObjectStore:
    """Return the store for application-owned files."""
    settings = get_settings()
    if settings.image_storage_backend == "s3":
        from app.services.s3_storage import S3Storage

        return S3Storage(settings.s3_bucket, region=settings.s3_region, prefix=settings.s3_prefix)

    from app.services.filesystem_storage import FileSystemStorage

    return FileSystemStorage(settings.storage_path)
