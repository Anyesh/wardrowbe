#!/usr/bin/env python3
"""Copy and verify the database's photo objects between local storage and S3."""

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import select, union
from sqlalchemy.ext.asyncio import AsyncSession

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.database import async_session_maker, engine
from app.models.item import ClothingItem, ItemImage
from app.models.outfit import Outfit
from app.services.filesystem_storage import FileSystemStorage
from app.services.object_store import ObjectStore
from app.services.s3_storage import S3Storage


def _copy_key(source: ObjectStore, destination: ObjectStore, key: str, verify_only: bool) -> None:
    content = source.read(key)
    try:
        existing = destination.read(key)
    except FileNotFoundError:
        if verify_only:
            raise
        destination.write(key, content)
        existing = destination.read(key)
    if existing != content:
        raise ValueError(f"Destination differs from source for {key}")


async def copy_photos(
    db: AsyncSession,
    source: ObjectStore,
    destination: ObjectStore,
    *,
    verify_only: bool = False,
) -> int:
    """Verify every distinct referenced photo key, copying missing objects when requested."""
    inventory = union(
        select(ClothingItem.image_path.label("key")),
        select(ClothingItem.medium_path),
        select(ClothingItem.thumbnail_path),
        select(ClothingItem.original_image_path),
        select(ItemImage.image_path),
        select(ItemImage.medium_path),
        select(ItemImage.thumbnail_path),
        select(Outfit.photo_path),
        select(Outfit.photo_medium_path),
        select(Outfit.photo_thumbnail_path),
        select(Outfit.worn_photo_path),
        select(Outfit.worn_photo_medium_path),
        select(Outfit.worn_photo_thumbnail_path),
    ).subquery()
    keys = await db.stream_scalars(
        select(inventory.c.key)
        .where(inventory.c.key.is_not(None), inventory.c.key != "")
        .order_by(inventory.c.key)
        .execution_options(yield_per=100)
    )
    count = 0
    try:
        async for key in keys:
            try:
                await asyncio.to_thread(_copy_key, source, destination, key, verify_only)
            except (OSError, ValueError) as error:
                raise RuntimeError(f"Could not copy or verify {key}: {error}") from error
            count += 1
    finally:
        await keys.close()
    return count


async def _run(direction: str, verify_only: bool) -> int:
    settings = get_settings()
    local = FileSystemStorage(settings.storage_path)
    s3 = S3Storage(settings.s3_bucket, region=settings.s3_region, prefix=settings.s3_prefix)
    source, destination = (local, s3) if direction == "to-s3" else (s3, local)
    try:
        async with async_session_maker() as db:
            return await copy_photos(db, source, destination, verify_only=verify_only)
    finally:
        await engine.dispose()


def main() -> None:
    """Run the operator's requested copy or read-only verification."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("direction", choices=["to-s3", "to-local"])
    parser.add_argument("--verify-only", action="store_true", help="Compare without writing.")
    args = parser.parse_args()
    try:
        count = asyncio.run(_run(args.direction, args.verify_only))
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Verified {count} photo objects.")


if __name__ == "__main__":
    main()
