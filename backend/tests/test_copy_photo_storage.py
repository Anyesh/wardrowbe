import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.services.filesystem_storage import FileSystemStorage
from scripts.copy_photo_storage import copy_photos


async def test_copy_and_verify_preserves_every_photo_key_and_refuses_overwrites(tmp_path):
    local = FileSystemStorage(tmp_path / "source")
    remote = FileSystemStorage(tmp_path / "destination")
    keys = {
        "owner/full.jpg",
        "owner/medium.jpg",
        "owner/thumb.jpg",
        "owner/backup.jpg",
        "owner/extra.jpg",
        "owner/extra-thumb.jpg",
        "owner/look.jpg",
        "owner/look-medium.jpg",
        "owner/look-thumb.jpg",
        "owner/worn.jpg",
        "owner/worn-medium.jpg",
        "owner/worn-thumb.jpg",
    }
    for key in keys:
        local.write(key, key.encode())
    local.write("owner/unreferenced.jpg", b"unused")
    remote.write("owner/full.jpg", b"owner/full.jpg")
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE clothing_items "
                "(image_path TEXT, medium_path TEXT, thumbnail_path TEXT, original_image_path TEXT)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE item_images (image_path TEXT, medium_path TEXT, thumbnail_path TEXT)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE outfits (photo_path TEXT, photo_medium_path TEXT, "
                "photo_thumbnail_path TEXT, worn_photo_path TEXT, worn_photo_medium_path TEXT, "
                "worn_photo_thumbnail_path TEXT)"
            )
            await conn.exec_driver_sql(
                "INSERT INTO outfits VALUES "
                "('owner/look.jpg', 'owner/look-medium.jpg', 'owner/look-thumb.jpg', "
                "'owner/worn.jpg', 'owner/worn-medium.jpg', 'owner/worn-thumb.jpg')"
            )
            await conn.exec_driver_sql(
                "INSERT INTO clothing_items VALUES "
                "('owner/full.jpg', 'owner/medium.jpg', 'owner/thumb.jpg', 'owner/backup.jpg')"
            )
            await conn.exec_driver_sql(
                "INSERT INTO item_images VALUES ('owner/extra.jpg', NULL, 'owner/extra-thumb.jpg'),"
                "('owner/full.jpg', '', NULL)"
            )

        async with async_sessionmaker(engine)() as db:
            with pytest.raises(RuntimeError, match="Could not copy or verify"):
                await copy_photos(db, local, remote, verify_only=True)
            assert await copy_photos(db, local, remote) == len(keys)
            assert await copy_photos(db, local, remote, verify_only=True) == len(keys)
            for key in keys:
                assert remote.read(key) == local.read(key)
            with pytest.raises(FileNotFoundError):
                remote.read("owner/unreferenced.jpg")

            restored = FileSystemStorage(tmp_path / "rollback")
            assert await copy_photos(db, remote, restored) == len(keys)
            assert restored.read("owner/backup.jpg") == local.read("owner/backup.jpg")
            remote.write("owner/backup.jpg", b"newer file")
            with pytest.raises(RuntimeError, match="Destination differs from source"):
                await copy_photos(db, local, remote)
            assert remote.read("owner/backup.jpg") == b"newer file"
    finally:
        await engine.dispose()
