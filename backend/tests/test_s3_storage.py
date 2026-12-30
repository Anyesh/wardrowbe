from datetime import UTC, datetime
from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import boto3
import pytest
from botocore.exceptions import EndpointConnectionError
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber
from PIL import Image
from pydantic import ValidationError
from starlette.requests import ClientDisconnect

from app.config import Settings
from app.services import object_store, s3_storage
from app.services.filesystem_storage import FileSystemStorage
from app.services.image_service import VARIANTS, ImageService
from app.services.object_store import InvalidObjectKey
from app.services.s3_storage import S3Storage
from app.utils.signed_urls import sign_image_url

BUCKET = "wardrowbe-private-test"
REGION = "eu-west-1"
MODIFIED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
LAST_MODIFIED = "Fri, 02 Jan 2026 03:04:05 GMT"
ETAG = '"s3-object-version"'


@pytest.fixture
def aws_client(monkeypatch):
    client = boto3.session.Session(
        aws_access_key_id="test", aws_secret_access_key="test", region_name=REGION
    ).client("s3")
    monkeypatch.setattr(s3_storage, "_client", lambda region: client)
    yield client
    client.close()


def _objects(key: str) -> dict[str, str]:
    return {"Bucket": BUCKET, "Key": f"photos/{key}"}


def _download(payload: bytes, *, content_range: str | None = None) -> dict:
    response = {
        "Body": StreamingBody(BytesIO(payload), len(payload)),
        "LastModified": MODIFIED,
        "ETag": ETAG,
        "ContentLength": len(payload),
        "ResponseMetadata": {"HTTPStatusCode": 206 if content_range else 200},
    }
    if content_range:
        response["ContentRange"] = content_range
    return response


def test_storage_configuration(monkeypatch):
    monkeypatch.setattr(object_store, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.delenv("IMAGE_STORAGE_BACKEND", raising=False)
    monkeypatch.setenv("S3_BUCKET", BUCKET)
    assert isinstance(object_store.get_object_store(), FileSystemStorage)

    monkeypatch.setenv("IMAGE_STORAGE_BACKEND", "s3")
    assert isinstance(object_store.get_object_store(), S3Storage)

    monkeypatch.setenv("S3_BUCKET", "  ")
    with pytest.raises(ValidationError, match="S3_BUCKET is required"):
        Settings(_env_file=None)


def test_sdk_configuration_supports_garage(monkeypatch, tmp_path):
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.setenv("AWS_IGNORE_CONFIGURED_ENDPOINT_URLS", "false")
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "https://s3.example.test")
    monkeypatch.setenv("AWS_REQUEST_CHECKSUM_CALCULATION", "when_required")
    monkeypatch.setenv("AWS_RESPONSE_CHECKSUM_VALIDATION", "when_required")

    s3_storage._client.cache_clear()
    client = s3_storage._client("garage")
    try:
        assert client.meta.endpoint_url == "https://s3.example.test"
        assert client.meta.config.request_checksum_calculation == "when_required"
        assert client.meta.config.response_checksum_validation == "when_required"

        # A custom endpoint uses path-style bucket addressing and the Garage
        # signing region. Generate a signed request locally, without network I/O.
        url = urlsplit(client.generate_presigned_url("get_object", Params=_objects("photo.jpg")))
        assert url.netloc == "s3.example.test"
        assert url.path == f"/{BUCKET}/photos/photo.jpg"
        assert parse_qs(url.query)["X-Amz-Credential"][0].endswith("/garage/s3/aws4_request")
    finally:
        client.close()
        s3_storage._client.cache_clear()


def test_s3_put_get_and_delete_use_the_same_key_and_close_the_body(aws_client):
    key = "user/photo.jpg"
    payload = b"private photo"
    buffer = BytesIO(payload)
    body = StreamingBody(buffer, len(payload))
    with Stubber(aws_client) as stub:
        stub.add_response("put_object", {}, {**_objects(key), "Body": payload})
        stub.add_response("get_object", {"Body": body}, _objects(key))
        stub.add_response("delete_object", {}, _objects(key))
        stub.add_response("delete_object", {}, _objects(key))

        store = S3Storage(BUCKET, region=REGION, prefix="/photos/")
        store.write(key, payload)
        assert store.read(key) == payload
        assert buffer.closed
        store.delete(key)
        store.delete(key)
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    ("code", "status", "error"),
    [
        ("NoSuchKey", 404, FileNotFoundError),
        ("AccessDenied", 403, OSError),
        ("NoSuchBucket", 404, OSError),
    ],
)
def test_s3_distinguishes_missing_keys_from_service_failures(aws_client, code, status, error):
    key = "user/missing.jpg"
    with Stubber(aws_client) as stub:
        stub.add_client_error(
            "get_object",
            service_error_code=code,
            http_status_code=status,
            expected_params=_objects(key),
        )
        with pytest.raises(error) as failure:
            S3Storage(BUCKET, prefix="photos").read(key)
        assert type(failure.value) is error
        stub.assert_no_pending_responses()


def test_s3_connection_errors_are_reported_as_storage_failures(aws_client, monkeypatch):
    def unavailable(**kwargs):
        raise EndpointConnectionError(endpoint_url="https://s3.example.test")

    monkeypatch.setattr(aws_client, "put_object", unavailable)
    with pytest.raises(OSError, match="S3 write failed"):
        S3Storage(BUCKET).write("user/photo.jpg", b"photo")


def test_s3_rejects_non_relative_keys_before_making_a_request(aws_client):
    store = S3Storage(BUCKET, prefix="photos")
    with Stubber(aws_client), pytest.raises(InvalidObjectKey):
        store.write("../other/photo.jpg", b"photo")


async def test_s3_upload_signed_delivery_and_deletion(
    aws_client, client, auth_headers, test_user, monkeypatch
):
    monkeypatch.setenv("IMAGE_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("S3_BUCKET", BUCKET)
    monkeypatch.setenv("S3_REGION", REGION)
    monkeypatch.setenv("S3_PREFIX", "photos")
    monkeypatch.setattr(object_store, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(ImageService, "_generate_filename", lambda self, ext=".jpg": "photo" + ext)
    with BytesIO() as data:
        Image.new("RGB", (160, 100), "navy").save(data, format="JPEG")
        payload = data.getvalue()
    keys = [f"{test_user.id}/photo{variant.suffix}.jpg" for variant in VARIANTS]

    with Stubber(aws_client) as stub:
        for key in keys:
            stub.add_response("put_object", {}, {**_objects(key), "Body": ANY})
        download = _download(payload)
        stub.add_response("get_object", download, _objects(keys[0]))
        for key in keys:
            stub.add_response("delete_object", {}, _objects(key))
        stub.add_client_error(
            "get_object",
            service_error_code="NoSuchKey",
            http_status_code=404,
            expected_params=_objects(keys[0]),
        )

        created = await client.post(
            "/api/v1/items",
            headers=auth_headers,
            data={"skip_ai": "true"},
            files={"image": ("photo.jpg", payload, "image/jpeg")},
        )
        assert created.status_code == 201, created.text
        photo = created.json()
        assert photo["image_path"] == keys[0]
        assert (await client.get(photo["image_url"].split("?")[0])).status_code == 401
        served = await client.get(photo["image_url"])
        assert served.status_code == 200 and served.content == payload
        assert served.headers["cache-control"].startswith("private")
        assert served.headers["etag"] == ETAG
        assert served.headers["last-modified"] == LAST_MODIFIED
        assert served.headers["content-length"] == str(len(payload))
        assert served.headers["accept-ranges"] == "bytes"
        with pytest.raises(ValueError, match="closed file"):
            download["Body"].tell()
        deleted = await client.delete(f"/api/v1/items/{photo['id']}", headers=auth_headers)
        assert deleted.status_code == 204, deleted.text
        assert (await client.get(photo["image_url"])).status_code == 404
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    "validators",
    [
        {"If-None-Match": ETAG},
        {"If-None-Match": "*"},
        {"If-None-Match": f'"old", W/{ETAG}'},
        {"If-Modified-Since": LAST_MODIFIED},
        {"If-Modified-Since": "Fri, 02 Jan 2026 03:04:06 GMT"},
        {"If-None-Match": ETAG, "Range": "bytes=1-3", "If-Range": ETAG},
    ],
)
async def test_s3_cache_hit_uses_only_metadata(aws_client, client, monkeypatch, validators):
    store = S3Storage(BUCKET, prefix="photos")
    monkeypatch.setattr("app.api.images.get_object_store", lambda: store)
    key = f"{uuid4()}/photo.jpg"
    # Validators must never let a caller probe a private object's existence.
    unauthorized = await client.get(sign_image_url(key).split("?")[0], headers=validators)
    assert unauthorized.status_code == 401
    with Stubber(aws_client) as stub:
        stub.add_response("head_object", {"ETag": ETAG, "LastModified": MODIFIED}, _objects(key))
        response = await client.get(sign_image_url(key), headers=validators)
        assert response.status_code == 304 and not response.content
        assert response.headers["etag"] == ETAG
        assert response.headers["last-modified"] == LAST_MODIFIED
        assert response.headers["cache-control"].startswith("private")
        assert "content-length" not in response.headers
        assert "content-range" not in response.headers
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    "validators",
    [
        {"If-None-Match": '"different"', "If-Modified-Since": LAST_MODIFIED},
        {"If-Modified-Since": "Fri, 02 Jan 2026 03:04:04 GMT"},
        {"If-Modified-Since": "invalid"},
    ],
)
async def test_s3_stale_or_invalid_validators_stream_current_photo(
    aws_client, client, monkeypatch, validators
):
    store = S3Storage(BUCKET, prefix="photos")
    monkeypatch.setattr("app.api.images.get_object_store", lambda: store)
    key = f"{uuid4()}/photo.jpg"
    with Stubber(aws_client) as stub:
        stub.add_response("head_object", {"ETag": ETAG, "LastModified": MODIFIED}, _objects(key))
        stub.add_response("get_object", _download(b"current"), _objects(key))
        response = await client.get(sign_image_url(key), headers=validators)
        assert response.status_code == 200 and response.content == b"current"
        stub.assert_no_pending_responses()


async def test_s3_stale_cache_validator_and_matching_if_range_share_one_head(
    aws_client, client, monkeypatch
):
    store = S3Storage(BUCKET, prefix="photos")
    monkeypatch.setattr("app.api.images.get_object_store", lambda: store)
    key = f"{uuid4()}/photo.jpg"
    params = _objects(key)
    with Stubber(aws_client) as stub:
        stub.add_response("head_object", {"ETag": ETAG, "LastModified": MODIFIED}, params)
        stub.add_response(
            "get_object",
            _download(b"urr", content_range="bytes 1-3/7"),
            {**params, "Range": "bytes=1-3", "IfMatch": ETAG},
        )
        response = await client.get(
            sign_image_url(key),
            headers={"If-None-Match": '"old"', "Range": "bytes=1-3", "If-Range": ETAG},
        )
        assert response.status_code == 206 and response.content == b"urr"
        assert response.headers["content-range"] == "bytes 1-3/7"
        stub.assert_no_pending_responses()


@pytest.mark.parametrize("if_range", [None, ETAG, LAST_MODIFIED, '"old-version"'])
async def test_s3_signed_image_single_range_and_if_range(aws_client, client, monkeypatch, if_range):
    store = S3Storage(BUCKET, prefix="photos")
    monkeypatch.setattr("app.api.images.get_object_store", lambda: store)
    key = f"{uuid4()}/photo.jpg"
    payload = b"wardrobe" * 1024
    request_headers = {"Range": "bytes=1-3"}
    params = _objects(key)
    if if_range is not None:
        request_headers["If-Range"] = if_range

    with Stubber(aws_client) as stub:
        if if_range is not None:
            stub.add_response("head_object", {"ETag": ETAG, "LastModified": MODIFIED}, params)

        if if_range == '"old-version"':
            download = _download(payload)
            stub.add_response("get_object", download, params)
        else:
            download = _download(payload[1:4], content_range=f"bytes 1-3/{len(payload)}")
            range_params = {**params, "Range": "bytes=1-3"}
            if if_range is not None:
                range_params["IfMatch"] = ETAG
            stub.add_response("get_object", download, range_params)

        served = await client.get(sign_image_url(key), headers=request_headers)
        if if_range == '"old-version"':
            assert served.status_code == 200 and served.content == payload
            assert "content-range" not in served.headers
        else:
            assert served.status_code == 206 and served.content == payload[1:4]
            assert served.headers["content-range"] == f"bytes 1-3/{len(payload)}"
            assert served.headers["content-length"] == "3"
        assert served.headers["etag"] == ETAG
        assert served.headers["last-modified"] == LAST_MODIFIED
        with pytest.raises(ValueError, match="closed file"):
            download["Body"].tell()
        stub.assert_no_pending_responses()


async def test_s3_if_range_replacement_returns_complete_image(aws_client, client, monkeypatch):
    store = S3Storage(BUCKET, prefix="photos")
    monkeypatch.setattr("app.api.images.get_object_store", lambda: store)
    key = f"{uuid4()}/photo.jpg"
    params = _objects(key)
    with Stubber(aws_client) as stub:
        stub.add_response("head_object", {"ETag": ETAG, "LastModified": MODIFIED}, params)
        stub.add_client_error(
            "get_object",
            service_error_code="PreconditionFailed",
            http_status_code=412,
            expected_params={**params, "Range": "bytes=1-3", "IfMatch": ETAG},
        )
        download = _download(b"new image")
        download["ETag"] = '"new-version"'
        stub.add_response("get_object", download, params)
        served = await client.get(
            sign_image_url(key), headers={"Range": "bytes=1-3", "If-Range": ETAG}
        )
        assert served.status_code == 200 and served.content == b"new image"
        assert served.headers["etag"] == '"new-version"'
        stub.assert_no_pending_responses()


async def test_s3_unsatisfiable_range_and_multiple_ranges(aws_client, client, monkeypatch):
    store = S3Storage(BUCKET, prefix="photos")
    monkeypatch.setattr("app.api.images.get_object_store", lambda: store)
    key = f"{uuid4()}/photo.jpg"
    params = _objects(key)
    payload = b"wardrobe"
    with Stubber(aws_client) as stub:
        stub.add_client_error(
            "get_object",
            service_error_code="InvalidRange",
            http_status_code=416,
            expected_params={**params, "Range": "bytes=99-100"},
        )
        stub.add_response("head_object", {"ContentLength": len(payload)}, params)
        stub.add_response("get_object", _download(payload), params)

        invalid = await client.get(sign_image_url(key), headers={"Range": "bytes=99-100"})
        assert invalid.status_code == 416
        assert invalid.headers["content-range"] == f"bytes */{len(payload)}"
        multiple = await client.get(sign_image_url(key), headers={"Range": "bytes=0-1,4-5"})
        assert multiple.status_code == 200 and multiple.content == payload
        stub.assert_no_pending_responses()


async def test_s3_response_reads_lazily_and_closes_on_disconnect(aws_client):
    key = "user/photo.jpg"
    download = _download(b"image" * 20000)
    body = download["Body"]
    with Stubber(aws_client) as stub:
        stub.add_response("get_object", download, _objects(key))
        response = S3Storage(BUCKET, prefix="photos").get_response(
            key, request_headers={}, media_type="image/jpeg", headers={}
        )
        assert body.tell() == 0

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                raise OSError("client disconnected")

        with pytest.raises(ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        with pytest.raises(ValueError, match="closed file"):
            body.tell()
        stub.assert_no_pending_responses()
