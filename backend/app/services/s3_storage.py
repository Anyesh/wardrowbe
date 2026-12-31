import re
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from email.utils import format_datetime, parsedate_to_datetime
from functools import lru_cache

from boto3.session import Session
from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from botocore.response import StreamingBody
from fastapi.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from app.services.object_store import split_object_key

SINGLE_BYTE_RANGE = re.compile(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)", re.IGNORECASE)


@lru_cache(maxsize=1)
def _client(region: str | None) -> BaseClient:
    # Create the client on first use in the storage thread. Credential discovery
    # can make network calls, and subsequent requests can reuse its connections.
    return Session().client(
        "s3",
        region_name=region,
        config=Config(
            connect_timeout=5,
            read_timeout=15,
            retries={"mode": "standard", "total_max_attempts": 3},
        ),
    )


@contextmanager
def _s3_errors(operation: str, key: str) -> Iterator[None]:
    try:
        yield
    except ClientError as error:
        code = error.response["Error"].get("Code")
        if code in {"NoSuchKey", "NotFound", "404"}:
            raise FileNotFoundError(key) from error
        raise OSError(f"S3 {operation} failed for {key} ({code})") from error
    except BotoCoreError as error:
        raise OSError(f"S3 {operation} failed for {key}") from error


def _http_date(value: datetime) -> str:
    return format_datetime(value.astimezone(UTC), usegmt=True)


def _not_modified(request_headers: Mapping[str, str], etag: str, modified: datetime) -> bool:
    # If-None-Match takes precedence, even when none of the supplied tags match.
    tags = request_headers.get("if-none-match")
    if tags is not None:
        # Weak comparison ignores W/. A comma inside a quoted tag is part of the tag.
        return tags.strip() == "*" or etag in re.findall(r'"[^"]*"', tags)

    since = request_headers.get("if-modified-since")
    if not since:
        return False
    try:
        date = parsedate_to_datetime(since)
        if date.tzinfo is None:
            date = date.replace(tzinfo=UTC)
        return modified.replace(microsecond=0) <= date
    except (TypeError, ValueError, OverflowError):
        return False


class _S3StreamingResponse(StreamingResponse):
    """Stream an S3 body and release its connection even if the client disconnects."""

    def __init__(
        self, body: StreamingBody, *, status_code: int, media_type: str, headers: Mapping[str, str]
    ) -> None:
        self._s3_body = body
        super().__init__(
            body.iter_chunks(chunk_size=64 * 1024),
            status_code=status_code,
            media_type=media_type,
            headers=headers,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._s3_body.close()


class S3Storage:
    """Store private objects under a bucket and optional key prefix."""

    def __init__(self, bucket: str, *, region: str = "", prefix: str = "") -> None:
        self._bucket = bucket.strip()
        if not self._bucket:
            raise ValueError("S3_BUCKET is required")
        self._region = region.strip() or None
        prefix = prefix.strip().strip("/")
        self._prefix = "/".join(split_object_key(prefix)) + "/" if prefix else ""

    def _key(self, key: str) -> str:
        return self._prefix + "/".join(split_object_key(key))

    def read(self, key: str) -> bytes:
        """Read an object's contents."""
        object_key = self._key(key)
        with _s3_errors("read", key):
            response = _client(self._region).get_object(Bucket=self._bucket, Key=object_key)
            with closing(response["Body"]) as body:
                return body.read()

    def get_response(
        self,
        key: str,
        *,
        request_headers: Mapping[str, str],
        media_type: str,
        headers: Mapping[str, str],
    ) -> Response:
        """Stream a private object and let S3 retrieve requested byte ranges."""
        params = {"Bucket": self._bucket, "Key": self._key(key)}
        requested_range = request_headers.get("range", "").strip()
        if_range = request_headers.get("if-range")

        with _s3_errors("read", key):
            client = _client(self._region)
            range_options: dict[str, str] = {}
            # S3 supports one range. Ignore other range requests and serve the full object.
            if SINGLE_BYTE_RANGE.fullmatch(requested_range):
                range_options["Range"] = requested_range.lower()

            # Evaluate cache validators before Range. Share the metadata lookup
            # with If-Range and avoid opening an S3 body for a cache hit.
            revalidate = (
                "if-none-match" in request_headers or "if-modified-since" in request_headers
            )
            if revalidate or (range_options and if_range is not None):
                metadata = client.head_object(**params)
                etag = metadata["ETag"]
                modified = metadata["LastModified"]
                if _not_modified(request_headers, etag, modified):
                    return Response(
                        status_code=304,
                        headers={**headers, "ETag": etag, "Last-Modified": _http_date(modified)},
                    )
                if range_options and if_range is not None:
                    if if_range in (etag, _http_date(modified)):
                        # Pin the range to the version we just checked.
                        range_options["IfMatch"] = etag
                    else:
                        range_options.clear()

            try:
                response = client.get_object(**params, **range_options)
            except ClientError as error:
                status_code = error.response["ResponseMetadata"]["HTTPStatusCode"]
                if "IfMatch" in range_options and status_code == 412:
                    response = client.get_object(**params)
                elif range_options and status_code == 416:
                    size = client.head_object(**params)["ContentLength"]
                    return Response(
                        status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"}
                    )
                else:
                    raise

        body = response["Body"]
        try:
            response_headers = {
                **headers,
                "ETag": response["ETag"],
                "Last-Modified": _http_date(response["LastModified"]),
                "Content-Length": str(response["ContentLength"]),
                "Accept-Ranges": "bytes",
                # Preserve the byte representation and strong ETag through the
                # application's gzip middleware, especially for partial responses.
                "Content-Encoding": "identity",
            }
            if "ContentRange" in response:
                response_headers["Content-Range"] = response["ContentRange"]
            return _S3StreamingResponse(
                body,
                status_code=response["ResponseMetadata"]["HTTPStatusCode"],
                media_type=media_type,
                headers=response_headers,
            )
        except BaseException:
            body.close()
            raise

    def write(self, key: str, data: bytes) -> None:
        """Store or replace an object using the bucket's access policy."""
        object_key = self._key(key)
        with _s3_errors("write", key):
            _client(self._region).put_object(Bucket=self._bucket, Key=object_key, Body=data)

    def delete(self, key: str) -> None:
        """Delete the current object, if present."""
        object_key = self._key(key)
        with _s3_errors("delete", key):
            _client(self._region).delete_object(Bucket=self._bucket, Key=object_key)
