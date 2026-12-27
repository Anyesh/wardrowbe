import asyncio
import os
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi.responses import Response
from PIL import Image

from app.services import background_removal
from app.services.ai_service import ClothingTags
from app.services.filesystem_storage import FileSystemStorage
from app.services.image_service import ImageService
from app.services.object_store import InvalidObjectKey
from app.utils.signed_urls import sign_image_url
from app.workers import tagging
from app.workers.background_removal import remove_item_background_job


class MemoryStore:
    def __init__(self):
        self.data: dict[str, bytes] = {}

    def read(self, key: str) -> bytes:
        try:
            return self.data[key]
        except KeyError as e:
            raise FileNotFoundError(key) from e

    def get_response(
        self,
        key: str,
        *,
        request_headers: Mapping[str, str],
        media_type: str,
        headers: Mapping[str, str],
    ) -> Response:
        return Response(content=self.read(key), media_type=media_type, headers=headers)

    def write(self, key: str, data: bytes) -> None:
        self.data[key] = data

    def delete(self, key: str) -> None:
        self.data.pop(key, None)


def _jpeg() -> bytes:
    with BytesIO() as data:
        Image.new("RGB", (160, 100), "red").save(data, format="JPEG")
        return data.getvalue()


def test_filesystem_storage_reads_existing_files_and_deletes_idempotently(tmp_path):
    root = tmp_path / "uploads"
    folder = root / "user"
    folder.mkdir(parents=True)
    (folder / "legacy.jpg").write_bytes(b"legacy")
    store = FileSystemStorage(root)

    assert store.read("user/legacy.jpg") == b"legacy"
    store.write("new-user/photo.jpg", b"new")
    assert store.read("new-user/photo.jpg") == b"new"
    store.delete("new-user/photo.jpg")
    store.delete("new-user/photo.jpg")
    with pytest.raises(FileNotFoundError):
        store.read("new-user/photo.jpg")

    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"outside")
    for key in ("../outside.jpg", str(outside), "user\\..\\outside.jpg"):
        with pytest.raises(InvalidObjectKey):
            store.read(key)
        with pytest.raises(InvalidObjectKey):
            store.write(key, b"unsafe")
        with pytest.raises(InvalidObjectKey):
            store.delete(key)
    assert outside.read_bytes() == b"outside"


async def test_failed_variant_write_discards_unpublished_objects():
    class FailingStore(MemoryStore):
        def write(self, key: str, data: bytes) -> None:
            super().write(key, data)
            if key.endswith("_medium.jpg"):
                raise OSError("Write interrupted")

    store = FailingStore()
    with pytest.raises(OSError, match="Write interrupted"):
        await ImageService(store).process_and_store(uuid4(), _jpeg(), "photo.jpg")
    assert not store.data


async def test_cancelled_upload_waits_for_writes_and_discards_all_variants():
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    class PausedStore(MemoryStore):
        def write(self, key: str, data: bytes) -> None:
            super().write(key, data)
            if key.endswith("_medium.jpg"):
                loop.call_soon_threadsafe(started.set)
                assert release.wait(5)

    store = PausedStore()
    service = ImageService(store)
    upload = asyncio.create_task(service.process_and_store(uuid4(), _jpeg(), "photo.jpg"))
    try:
        await asyncio.wait_for(started.wait(), 5)
        upload.cancel()
        await asyncio.sleep(0)
        assert not upload.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await upload
    assert not store.data


async def test_cancelled_edit_keeps_the_existing_backup():
    store = MemoryStore()
    store.write("owner/backup.jpg", b"original")
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()

    def edit():
        store.write("owner/edited.jpg", b"edited")
        loop.call_soon_threadsafe(task.cancel)
        return {"image_path": "owner/edited.jpg", "original_image_path": "owner/backup.jpg"}

    with pytest.raises(asyncio.CancelledError):
        await ImageService(store).run_photo_write(edit)
    assert store.data == {"owner/backup.jpg": b"original"}


@pytest.mark.parametrize("byte_range", [None, "bytes=1-3"])
async def test_thumbnail_replacement_keeps_headers_and_body_on_the_same_version(
    client, tmp_path, monkeypatch, byte_range
):
    store = FileSystemStorage(tmp_path)
    monkeypatch.setattr("app.api.images.get_object_store", lambda: store)
    key = f"{uuid4()}/photo_thumb.jpg"
    url = sign_image_url(key)
    store.write(key, b"original")
    first = await client.get(url)
    serve = store.get_response

    def replace_before_streaming(*args, **kwargs):
        response = serve(*args, **kwargs)
        store.write(key, b"new")
        return response

    headers = {"Range": byte_range, "If-Range": first.headers["etag"]} if byte_range else {}
    with monkeypatch.context() as patch:
        patch.setattr(store, "get_response", replace_before_streaming)
        response = await client.get(url, headers=headers)

    assert response.headers["etag"] == first.headers["etag"]
    assert response.headers["last-modified"] == first.headers["last-modified"]
    if byte_range:
        assert response.status_code == 206 and response.content == b"rig"
        assert response.headers["content-range"] == "bytes 1-3/8"
        assert response.headers["content-length"] == "3"
    else:
        assert response.status_code == 200 and response.content == b"original"
        assert response.headers["content-length"] == "8"
    latest = await client.get(url, headers=headers)
    assert latest.status_code == 200 and latest.content == b"new"
    assert latest.headers["etag"] != first.headers["etag"]


async def test_signed_local_images_keep_validators_and_byte_ranges(client, tmp_path, monkeypatch):
    store = FileSystemStorage(tmp_path)
    serve = Mock(wraps=store.get_response)
    monkeypatch.setattr(store, "get_response", serve)
    monkeypatch.setattr("app.api.images.get_object_store", lambda: store)
    key = f"{uuid4()}/photo.jpg"
    url = sign_image_url(key)
    timestamp = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC).timestamp()

    store.write(key, b"wardrobe")
    os.utime(tmp_path / key, (timestamp, timestamp))
    first = await client.get(url)
    assert first.status_code == 200 and first.content == b"wardrobe"
    assert first.headers["etag"]
    assert first.headers["last-modified"] == "Thu, 02 Jan 2025 03:04:05 GMT"
    assert first.headers["cache-control"] == "private, max-age=3600, must-revalidate"
    assert first.headers["content-length"] == "8"
    assert first.headers["accept-ranges"] == "bytes"

    partial = await client.get(
        url, headers={"Range": "bytes=1-3", "If-Range": first.headers["etag"]}
    )
    assert partial.status_code == 206 and partial.content == b"ard"
    assert partial.headers["content-range"] == "bytes 1-3/8"
    assert partial.headers["last-modified"] == first.headers["last-modified"]
    assert partial.headers["etag"] == first.headers["etag"]
    assert partial.headers["content-length"] == "3"
    assert serve.call_args.kwargs["request_headers"]["range"] == "bytes=1-3"
    assert serve.call_args.kwargs["request_headers"]["if-range"] == first.headers["etag"]

    stale = await client.get(url, headers={"Range": "bytes=1-3", "If-Range": '"stale"'})
    assert stale.status_code == 200 and stale.content == b"wardrobe"

    invalid = await client.get(url, headers={"Range": "bytes=99-100"})
    assert invalid.status_code == 416
    assert invalid.headers["content-range"] in {"*/8", "bytes */8"}


async def test_photo_lifecycle_with_no_filesystem_paths(
    client, auth_headers, session_maker, monkeypatch
):
    store = MemoryStore()
    monkeypatch.setattr("app.services.filesystem_storage.FileSystemStorage", lambda root: store)
    redis = AsyncMock()
    redis.enqueue_job.return_value = SimpleNamespace(job_id=str(uuid4()))
    monkeypatch.setattr("app.api.items.create_pool", AsyncMock(return_value=redis))
    analyzed = AsyncMock(return_value=ClothingTags(type="shirt", primary_color="red"))
    monkeypatch.setattr(
        tagging, "AIService", lambda **kwargs: SimpleNamespace(analyze_image=analyzed)
    )
    monkeypatch.setattr(
        background_removal,
        "get_provider",
        lambda: SimpleNamespace(remove=lambda image: image.convert("RGBA")),
    )
    worker = {"db_session_factory": session_maker}
    upload = {"image": ("photo.jpg", _jpeg(), "image/jpeg")}

    created = await client.post("/api/v1/items", headers=auth_headers, files=upload)
    assert created.status_code == 201, created.text
    item = created.json()
    item_url = f"/api/v1/items/{item['id']}"
    original_key = item["image_path"]
    original = store.read(original_key)
    assert redis.enqueue_job.call_args.args == ("tag_item_image", item["id"], original_key)
    served = await client.get(item["image_url"])
    assert served.status_code == 200 and served.content == original
    assert (await tagging.tag_item_image(worker, item["id"], original_key))["status"] == "success"
    analyzed.assert_awaited_once()
    assert analyzed.await_args.args[0]() == original

    removal = await client.post(
        f"{item_url}/remove-background", headers=auth_headers, json={"bg_color": "#ffffff"}
    )
    assert removal.status_code == 200, removal.text
    result = await remove_item_background_job(
        {**worker, "job_id": removal.json()["job_id"]}, item["id"], "#ffffff"
    )
    assert result["status"] == "success"
    assert store.read(original_key) == original
    undone = await client.post(f"{item_url}/restore-original", headers=auth_headers)
    assert undone.status_code == 200, undone.text
    assert original_key not in store.data

    deleted = await client.delete(item_url, headers=auth_headers)
    assert deleted.status_code == 204, deleted.text
    assert not store.data
