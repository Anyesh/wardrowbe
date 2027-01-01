"""Restores a backup made by backup_service, in place of an account's content or added to it.

The file comes from the user, so nothing in it is trusted: every id is replaced by a new one, photos
get new names in the user's own folder, only photos that open as images are stored, and members of
the archive are only ever looked up by name, never extracted to a path they choose.
"""

import json
import logging
import shutil
import time as clock
import types
import typing
import uuid
import zipfile
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from graphlib import CycleError, TopologicalSorter
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import UUID

from PIL import Image
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import ARRAY, JSON, Numeric, delete, null, select, update
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.models import ClothingItem, ItemPairScore, Outfit, User, UserPreference
from app.models.item import ItemStatus
from app.schemas.preference import AIEndpoint
from app.schemas.user import DisplayName, Latitude, Longitude, PlaceName
from app.services.backup_service import (
    BACKUP_FORMAT,
    BACKUP_VERSION,
    DATA_NAME,
    MANIFEST_NAME,
    PHOTOS_DIR,
    SKIPPED_COLUMNS,
    TABLES,
    is_photo_column,
    photo_paths,
)
from app.services.object_store import InvalidObjectKey, ObjectStore, get_object_store
from app.services.restore_merge import Fingerprint, MergePlan, plan_merge
from app.services.suggestion_cache import clear_suggestions
from app.utils.ai_endpoints import merge_endpoints
from app.utils.errors import CodedValueError
from app.utils.garment_vocabulary import OCCASIONS
from app.utils.locale import is_supported_locale
from app.utils.numbers import invalid_body_measurement
from app.utils.timezone import is_valid_timezone
from app.utils.uploads import BYTES_PER_MB

logger = logging.getLogger(__name__)

# Below the 50 MB body limit of the bundled nginx, and small enough to hold in memory.
CHUNK_SIZE = 8 * BYTES_PER_MB
UPLOADS_DIR = ".restore"
ABANDONED_AFTER_SECONDS = 24 * 60 * 60

_MAX_DATA_SIZE = 100 * BYTES_PER_MB
_MAX_MANIFEST_SIZE = 10 * BYTES_PER_MB
# Far above any photo the app stores, which are all scaled down and compressed.
_MAX_PHOTO_SIZE = 50 * BYTES_PER_MB
_EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
_BROKEN_ARCHIVE = (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError)


class BackupInvalidError(CodedValueError):
    code = "BACKUP_INVALID"

    def __init__(self, reason: str):
        super().__init__(f"Not a usable backup: {reason}")


class BackupTooNewError(CodedValueError):
    code = "BACKUP_TOO_NEW"

    def __init__(self) -> None:
        super().__init__("The backup was made by a newer version")


class BackupTooLargeError(CodedValueError):
    code = "BACKUP_TOO_LARGE"

    def __init__(self, limit_mb: int):
        super().__init__(f"The backup exceeds the {limit_mb} MB limit", limit=limit_mb)


class BackupNoSpaceError(CodedValueError):
    code = "BACKUP_NO_SPACE"

    def __init__(self) -> None:
        super().__init__("Not enough free disk space to restore the backup")


class BackupUploadError(CodedValueError):
    code = "BACKUP_UPLOAD_INTERRUPTED"

    def __init__(self) -> None:
        super().__init__("The upload was interrupted or has expired")


@dataclass(frozen=True)
class BackupSummary:
    created_at: datetime | None
    items: int
    outfits: int
    photos: int
    missing_photos: int
    new_items: int
    new_outfits: int


# --- Upload -----------------------------------------------------------------------------------


class RestoreUpload:
    """A backup being uploaded, kept under STORAGE_PATH because every API replica shares it."""

    def __init__(self, user_id: UUID, storage_path: Path | None = None):
        self._root = (storage_path or Path(get_settings().storage_path)) / UPLOADS_DIR
        self._folder = self._root / str(user_id)

    def _file(self, upload_id: UUID) -> Path:
        return self._folder / f"{upload_id}.zip"

    def start(self, size: int) -> UUID:
        limit_mb = get_settings().max_backup_size_mb
        if size > limit_mb * BYTES_PER_MB:
            raise BackupTooLargeError(limit_mb)
        self._remove_abandoned()
        shutil.rmtree(self._folder, ignore_errors=True)
        self._folder.mkdir(parents=True)
        # Once for the upload and once for the photos, which are copied before the old ones go.
        if shutil.disk_usage(self._folder).free < 2 * size:
            raise BackupNoSpaceError()
        upload_id = uuid.uuid4()
        self._file(upload_id).touch()
        return upload_id

    def _remove_abandoned(self) -> None:
        if not self._root.is_dir():
            return
        cutoff = clock.time() - ABANDONED_AFTER_SECONDS
        for folder in self._root.iterdir():
            if folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder, ignore_errors=True)

    def write(self, upload_id: UUID, offset: int, chunk: bytes) -> int:
        limit_mb = get_settings().max_backup_size_mb
        if offset + len(chunk) > limit_mb * BYTES_PER_MB:
            raise BackupTooLargeError(limit_mb)
        path = self.path(upload_id)
        # A chunk may arrive twice when its answer was lost, but never leave a gap behind it.
        if offset > path.stat().st_size:
            raise BackupUploadError()
        with path.open("r+b") as target:
            target.seek(offset)
            target.write(chunk)
            target.truncate()
        return offset + len(chunk)

    def path(self, upload_id: UUID) -> Path:
        path = self._file(upload_id)
        if not path.is_file():
            raise BackupUploadError()
        return path

    def discard(self) -> None:
        shutil.rmtree(self._folder, ignore_errors=True)


# --- Reading the archive ------------------------------------------------------------------------


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _read_json(archive: zipfile.ZipFile, name: str, max_size: int) -> dict[str, Any]:
    try:
        info = archive.getinfo(name)
    except KeyError:
        raise BackupInvalidError(f"{name} is missing") from None
    if info.file_size > max_size:
        raise BackupInvalidError(f"{name} is too large")
    try:
        value = json.loads(archive.read(info), parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        raise BackupInvalidError(f"{name} is not readable") from None
    if not isinstance(value, dict):
        raise BackupInvalidError(f"{name} is not an object")
    return value


@dataclass(frozen=True)
class _Content:
    manifest: dict[str, Any]
    profile: dict[str, Any]
    tables: dict[str, list[dict[str, Any]]]


def _read_content(archive: zipfile.ZipFile) -> _Content:
    manifest = _read_json(archive, MANIFEST_NAME, _MAX_MANIFEST_SIZE)
    version = manifest.get("version")
    if manifest.get("format") != BACKUP_FORMAT or type(version) is not int or version < 1:
        raise BackupInvalidError("unknown format")
    if version > BACKUP_VERSION:
        raise BackupTooNewError()

    data = _read_json(archive, DATA_NAME, _MAX_DATA_SIZE)
    profile, stored = data.get("profile"), data.get("tables")
    if not isinstance(profile, dict) or not isinstance(stored, dict):
        raise BackupInvalidError("incomplete data")
    tables = {}
    for model, _ in TABLES:
        rows = stored.get(model.__tablename__, [])
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise BackupInvalidError(f"{model.__tablename__} is not a list of rows")
        for row in rows:
            for key, value in row.items():
                if is_photo_column(key) and not isinstance(value, str | None):
                    raise BackupInvalidError(f"{key} is not a path")
        tables[model.__tablename__] = rows
    return _Content(manifest, profile, tables)


def _open_archive(path: Path) -> zipfile.ZipFile:
    archive = zipfile.ZipFile(path)
    # Stored photos do not shrink, so an archive that unpacks to more than may be uploaded is a bomb.
    if sum(info.file_size for info in archive.infolist()) > (
        get_settings().max_backup_size_mb * BYTES_PER_MB + _MAX_DATA_SIZE
    ):
        archive.close()
        raise BackupInvalidError("it unpacks to too much data")
    return archive


def _fingerprints(archive: zipfile.ZipFile) -> dict[str, Fingerprint]:
    prefix = f"{PHOTOS_DIR}/"
    return {
        info.filename.removeprefix(prefix): (info.file_size, info.CRC)
        for info in archive.infolist()
        if info.filename.startswith(prefix)
    }


def _read_archive(path: Path) -> tuple[_Content, dict[str, Fingerprint]]:
    try:
        with _open_archive(path) as archive:
            return _read_content(archive), _fingerprints(archive)
    except _BROKEN_ARCHIVE:
        raise BackupInvalidError("the archive is damaged") from None


async def summarize(db: AsyncSession, user_id: UUID, path: Path) -> BackupSummary:
    content, photos = await run_in_threadpool(_read_archive, path)
    plan = await plan_merge(db, user_id, content.tables, photos, get_object_store())
    paths = photo_paths(content.tables)
    present = sum(photo in photos for photo in paths)
    try:
        created_at = datetime.fromisoformat(content.manifest["created_at"])
    except (KeyError, TypeError, ValueError):
        created_at = None
    return BackupSummary(
        created_at=created_at,
        items=len(content.tables[ClothingItem.__tablename__]),
        outfits=len(content.tables[Outfit.__tablename__]),
        photos=present,
        missing_photos=len(paths) - present,
        new_items=plan.new_items,
        new_outfits=plan.new_outfits,
    )


# --- Photos -------------------------------------------------------------------------------------


def _image_extension(data: bytes) -> str | None:
    max_pixels = get_settings().max_image_megapixels * 1_000_000
    try:
        with Image.open(BytesIO(data), formats=tuple(_EXTENSIONS)) as image:
            extension = _EXTENSIONS[image.format]
            if image.width * image.height > max_pixels:
                return None
            image.verify()
            return extension
    except Exception:
        # Pillow raises many unrelated types for a broken file; all of them mean "not a photo".
        return None


def _store_photos(
    archive: zipfile.ZipFile,
    paths: list[str],
    user_id: UUID,
    store: ObjectStore,
    written: list[str],
) -> dict[str, str]:
    """Store the photos under new names and map old path to new.

    A photo that is absent or broken still gets a name: its row then shows a missing photo, as it
    did when the backup was made, instead of making the whole backup unusable. `written` is filled
    as photos are stored, so that the caller can remove them after a failure at any point.
    """
    members = {info.filename: info for info in archive.infolist()}
    renamed = {}
    for old in paths:
        name = f"{user_id}/{uuid.uuid4().hex}"
        renamed[old] = f"{name}.jpg"
        info = members.get(f"{PHOTOS_DIR}/{old}")
        if info is None:
            continue
        data = archive.read(info) if info.file_size <= _MAX_PHOTO_SIZE else b""
        extension = _image_extension(data)
        if extension is None:
            logger.warning("Restore skipped a photo that is not a readable image")
            continue
        renamed[old] = f"{name}{extension}"
        # Listed first, because a write that fails may still have stored something.
        written.append(renamed[old])
        store.write(renamed[old], data)
    return renamed


def _remove_photos(store: ObjectStore, keys: Iterable[str]) -> None:
    for key in keys:
        try:
            store.delete(key)
        except (OSError, InvalidObjectKey):
            logger.warning("Could not remove a photo after a restore", exc_info=True)


# --- Rows ---------------------------------------------------------------------------------------


def _uuid(value: Any) -> UUID:
    if not isinstance(value, str):
        raise ValueError("not an id")
    return UUID(value)


def _json_types(model: Any, name: str) -> tuple[type, ...]:
    """The JSON types the model's annotation allows, so that a list cannot land in a dict column."""
    (annotation,) = typing.get_args(model.__annotations__[name])
    union = isinstance(annotation, types.UnionType) or typing.get_origin(annotation) is typing.Union
    options = typing.get_args(annotation) if union else (annotation,)
    return tuple(typing.get_origin(option) or option for option in options)


class _RowReader:
    def __init__(
        self,
        user_id: UUID,
        tables: Mapping[str, list[dict[str, Any]]],
        photos: Mapping[str, str],
        present: Mapping[str, dict[UUID, UUID]] | None = None,
    ):
        self._user_id = user_id
        self._photos = photos
        self._ids: dict[str, dict[UUID, UUID]] = {}
        for model, _ in TABLES:
            name = model.__tablename__
            # Rows the account already has, which new rows may refer to.
            self._ids[name] = dict((present or {}).get(name, {}))
            if "id" not in model.__table__.columns:
                continue
            for row in tables[name]:
                try:
                    old = _uuid(row.get("id"))
                except ValueError:
                    raise BackupInvalidError(f"a row of {name} has no id") from None
                if old in self._ids[name]:
                    raise BackupInvalidError(f"{name} has the same id twice")
                self._ids[name][old] = uuid.uuid4()
        # Ids are also kept inside JSON and array columns, such as the items worn instead.
        self._any_id = {
            str(old): str(new) for ids in self._ids.values() for old, new in ids.items()
        }

    def _with_new_ids(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._any_id.get(value, value)
        if isinstance(value, list):
            return [self._with_new_ids(entry) for entry in value]
        if isinstance(value, dict):
            return {
                self._any_id.get(key, key): self._with_new_ids(entry)
                for key, entry in value.items()
            }
        return value

    def _value(self, model: Any, column: Any, value: Any) -> Any:
        kind = column.type
        if value is None:
            # A plain None would be stored in a JSON column as the JSON value null.
            return null() if isinstance(kind, JSON) else None
        if isinstance(kind, JSON):
            if not isinstance(value, _json_types(model, column.key)):
                raise ValueError("unexpected JSON type")
            return self._with_new_ids(value)
        if isinstance(kind, ARRAY):
            if not isinstance(value, list):
                raise ValueError("not a list")
            if kind.item_type.python_type is UUID:
                return [UUID(self._any_id[entry]) for entry in value if entry in self._any_id]
            if not all(isinstance(entry, str) for entry in value):
                raise ValueError("not a list of texts")
            return value
        if isinstance(kind, SqlEnum):
            return kind.enum_class(value)
        python_type = kind.python_type
        if python_type is UUID:
            return _uuid(value)
        if python_type in (datetime, date, time):
            return python_type.fromisoformat(value)
        if isinstance(kind, Numeric) and python_type is Decimal:
            number = Decimal(value) if isinstance(value, str) else None
            if number is None or not number.is_finite():
                raise ValueError("not a decimal")
            return number
        if python_type is float and type(value) is int:
            return float(value)
        if type(value) is not python_type:
            raise ValueError(f"not a {python_type.__name__}")
        return value

    def read(self, model: Any, row: Mapping[str, Any]) -> dict[str, Any] | None:
        """The row to insert, or None when it belongs to a row that is not in the backup."""
        table = model.__table__
        values: dict[str, Any] = {}
        for column in table.columns:
            name = column.key
            if name == "user_id":
                values[name] = self._user_id
                continue
            if name in SKIPPED_COLUMNS or name not in row:
                continue
            raw = row[name]
            if is_photo_column(name):
                values[name] = self._photos[raw] if raw else raw
                continue
            try:
                value = self._value(model, column, raw)
            except (TypeError, ValueError, InvalidOperation, OverflowError):
                raise BackupInvalidError(f"{table.name}.{name} has an unusable value") from None
            if name == "id":
                value = self._ids[table.name][value]
            elif column.foreign_keys and value is not None:
                (foreign_key,) = column.foreign_keys
                value = self._ids[foreign_key.column.table.name].get(value)
                if value is None and not column.nullable:
                    return None
            values[name] = value
        return values


def _settle(model: Any, values: dict[str, Any]) -> None:
    if model is ClothingItem and values.get("status") == ItemStatus.processing:
        # Its job stayed behind, so it ends where the stale-job sweep in workers/worker.py would
        # put it, from where the user can start the analysis again.
        archived = values.get("is_archived")
        values["status"] = ItemStatus.archived if archived else ItemStatus.error
        values["processing_kind"] = None
        values["ai_started_at"] = None
    elif model is ItemPairScore and values["item1_id"] > values["item2_id"]:
        # Learning looks pairs up with the lower id first, and the new ids sort differently.
        values["item1_id"], values["item2_id"] = values["item2_id"], values["item1_id"]


def _endpoints(incoming: Any, current: list[dict] | None) -> list[dict]:
    # A backup never holds keys. An endpoint that is still set up here keeps its own, and any other
    # is stored without one, so that a URL from the file is never sent a key.
    if not get_settings().user_ai_endpoints_enabled:
        return current or []
    # Anything but a list here is the SQL null of an account without endpoints.
    incoming = incoming if isinstance(incoming, list) else []
    try:
        endpoints = [
            AIEndpoint.model_validate({"name": "", **endpoint, "api_key": None})
            for endpoint in incoming
        ]
    except (TypeError, ValidationError):
        raise BackupInvalidError("the AI endpoints are unusable") from None
    return merge_endpoints(endpoints, current)


_PROFILE_TYPES = {
    "display_name": TypeAdapter(DisplayName),
    "location_lat": TypeAdapter(Latitude | None),
    "location_lon": TypeAdapter(Longitude | None),
    "location_name": TypeAdapter(PlaceName | None),
}


def _apply_profile(user: User, profile: Mapping[str, Any]) -> None:
    """Take over what is valid; the account keeps its own value for the rest."""
    for name, adapter in _PROFILE_TYPES.items():
        if name not in profile:
            continue
        try:
            setattr(user, name, adapter.validate_python(profile[name]))
        except ValidationError:
            logger.warning("Restore kept the current %s: the backup's is not valid", name)
    locale, timezone = profile.get("locale"), profile.get("timezone")
    if isinstance(locale, str) and is_supported_locale(locale):
        user.locale = locale
    if isinstance(timezone, str) and is_valid_timezone(timezone):
        user.timezone = timezone
    if profile.get("onboarding_completed") is True:
        user.onboarding_completed = True
    measurements = profile.get("body_measurements")
    if "body_measurements" in profile and (
        measurements is None
        or (isinstance(measurements, dict) and invalid_body_measurement(measurements) is None)
    ):
        user.body_measurements = measurements


_SELF_REFERENCES = ("replaces_outfit_id", "cloned_from_outfit_id")


def _outfits_in_order(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Outfits after the ones they refer to, and the references to fill in after the insert.

    There are none of the latter unless outfits refer to each other in a circle. Filling them in is
    the last resort because a database trigger then sets updated_at to now.
    """
    by_id = {row["id"]: row for row in rows}
    # An outfit added to an account can also refer to one that is there already.
    references = {
        row["id"]: {row[name] for name in _SELF_REFERENCES if row.get(name) in by_id}
        for row in rows
    }
    try:
        return [by_id[outfit_id] for outfit_id in TopologicalSorter(references).static_order()], []
    except CycleError:
        links = [
            {"id": row["id"], **{name: row.pop(name, None) for name in _SELF_REFERENCES}}
            for row in rows
            if references[row["id"]]
        ]
        return rows, links


async def _lock_user(db: AsyncSession, user_id: UUID, *, allow_new_rows: bool) -> User:
    """Hold back any other restore until this one is committed.

    Unless `allow_new_rows`, rows that other requests add for the user have to wait as well.
    """
    # Loaded rows would clash with new ones under the same key, such as the preferences.
    db.expunge_all()
    query = select(User).where(User.id == user_id).with_for_update(key_share=allow_new_rows)
    return (await db.execute(query)).scalar_one()


async def _stored_photos(db: AsyncSession, user_id: UUID) -> set[str]:
    photos: set[str] = set()
    for model, belongs_to in TABLES:
        columns = [column for column in model.__table__.columns if is_photo_column(column.key)]
        if columns:
            for row in await db.execute(select(*columns).where(belongs_to(user_id))):
                photos.update(filter(None, row))
    return photos


async def _insert_rows(
    db: AsyncSession,
    reader: _RowReader,
    tables: Mapping[str, list[dict[str, Any]]],
    endpoints: list[dict] | None = None,
) -> None:
    for model, _ in TABLES:
        rows = [
            values
            for row in tables[model.__tablename__]
            if (values := reader.read(model, row)) is not None
        ]
        links: list[dict[str, Any]] = []
        if model is Outfit:
            rows, links = _outfits_in_order(rows)
        for values in rows:
            _settle(model, values)
            if model is UserPreference:
                values["ai_endpoints"] = _endpoints(values.get("ai_endpoints"), endpoints)
            db.add(model(**values))
        await db.flush()
        for link in links:
            await db.execute(
                update(Outfit)
                .where(Outfit.id == link.pop("id"))
                .values(**link)
                .execution_options(synchronize_session=False)
            )


async def _replace_rows(
    db: AsyncSession, user_id: UUID, content: _Content, photos: Mapping[str, str]
) -> set[str]:
    """Replace every row and return the photos that no row refers to any more."""
    reader = _RowReader(user_id, content.tables, photos)
    user = await _lock_user(db, user_id, allow_new_rows=False)
    old_photos = await _stored_photos(db, user_id)
    endpoints = await db.scalar(
        select(UserPreference.ai_endpoints).where(UserPreference.user_id == user_id)
    )
    for model, belongs_to in reversed(TABLES):
        await db.execute(
            delete(model).where(belongs_to(user_id)).execution_options(synchronize_session=False)
        )
    await _insert_rows(db, reader, content.tables, endpoints)
    _apply_profile(user, content.profile)
    await db.flush()
    return old_photos


def _is_bad_file(error: BaseException) -> bool:
    if isinstance(error, DBAPIError):
        # SQLSTATE classes 22 and 23: values the database refuses as too long, out of range,
        # missing or repeated. Anything else is trouble with the server, not with the file.
        return str(getattr(error.orig, "sqlstate", None) or "")[:2] in ("22", "23")
    return isinstance(error, (*_BROKEN_ARCHIVE, UnicodeEncodeError))


def _copy_photos(
    path: Path,
    tables: Mapping[str, list[dict[str, Any]]],
    user_id: UUID,
    store: ObjectStore,
    written: list[str],
) -> dict[str, str]:
    with _open_archive(path) as archive:
        return _store_photos(archive, photo_paths(tables), user_id, store, written)


async def _undo(
    db: AsyncSession, store: ObjectStore, written: list[str], error: BaseException
) -> None:
    """Leave the account as it was, and name the file as the cause when it was."""
    await db.rollback()
    await run_in_threadpool(_remove_photos, store, written)
    if _is_bad_file(error):
        logger.warning("Restore refused the file: %s", type(error).__name__)
        raise BackupInvalidError("its content is damaged") from error


async def _forget_suggestions(user_id: UUID) -> None:
    for occasion in OCCASIONS:
        await clear_suggestions(user_id, occasion)


async def replace_with_backup(db: AsyncSession, user_id: UUID, path: Path) -> None:
    """Replace the content of the account, or change nothing at all when anything fails."""
    store = get_object_store()
    # Ends the request's transaction: copying photos can take long and must not hold a connection.
    await db.commit()

    written: list[str] = []
    try:
        content, _ = await run_in_threadpool(_read_archive, path)
        photos = await run_in_threadpool(
            _copy_photos, path, content.tables, user_id, store, written
        )
        old_photos = await _replace_rows(db, user_id, content, photos)
    except BaseException as error:
        await _undo(db, store, written, error)
        raise
    # Outside the block above: when a commit fails halfway it may still have gone through, and then
    # the new photos are in use.
    await db.commit()

    # Only now that no row refers to them any more.
    await run_in_threadpool(_remove_photos, store, old_photos)
    await _forget_suggestions(user_id)


async def add_from_backup(db: AsyncSession, user_id: UUID, path: Path) -> MergePlan:
    """Add the items and outfits the account lacks, and change or delete nothing it has."""
    store = get_object_store()
    await db.commit()

    written: list[str] = []
    try:
        content, fingerprints = await run_in_threadpool(_read_archive, path)
        # Locked before comparing and while photos are copied, unlike in a replacement: two merges
        # at once would otherwise both find the same items missing and add them twice.
        await _lock_user(db, user_id, allow_new_rows=True)
        plan = await plan_merge(db, user_id, content.tables, fingerprints, store)
        photos = await run_in_threadpool(_copy_photos, path, plan.tables, user_id, store, written)
        await _insert_rows(db, _RowReader(user_id, plan.tables, photos, plan.present), plan.tables)
    except BaseException as error:
        await _undo(db, store, written, error)
        raise
    await db.commit()
    await _forget_suggestions(user_id)
    return plan
