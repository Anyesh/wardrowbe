from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from app.database import DbSession
from app.models import ClothingItem, Outfit, User
from app.services.backup_service import collect_backup, stream_backup
from app.services.restore_service import (
    CHUNK_SIZE,
    BackupUploadError,
    RestoreUpload,
    add_from_backup,
    replace_with_backup,
    summarize,
)
from app.utils.auth import get_current_user
from app.utils.errors import CodedValueError, http_error
from app.utils.rate_limit import rate_limit_by_user

router = APIRouter(prefix="/users/me/backup", tags=["Backup"])

CurrentUser = Annotated[User, Depends(get_current_user)]


class RestoreStart(BaseModel):
    size: int = Field(gt=0, description="Size of the backup file in bytes")


class RestoreStarted(BaseModel):
    upload_id: UUID
    chunk_size: int


class RestoreProgress(BaseModel):
    received: int


class ContentCount(BaseModel):
    items: int
    outfits: int


class BackupContent(ContentCount):
    model_config = ConfigDict(from_attributes=True)

    created_at: datetime | None
    photos: int
    missing_photos: int


class RestorePreview(BaseModel):
    backup: BackupContent
    current: ContentCount
    new: ContentCount = Field(description="What a merge would add")


class RestoreApply(BaseModel):
    # Without a default, because one of the two deletes everything the account has.
    mode: Literal["merge", "replace"]


class RestoreResult(BaseModel):
    added: ContentCount | None = Field(description="What a merge added, null for a replacement")


@router.get("", response_class=StreamingResponse)
async def download_backup(db: DbSession, current_user: CurrentUser) -> StreamingResponse:
    await rate_limit_by_user(current_user.id, "backup", max_requests=5, window_seconds=300)
    backup = await collect_backup(db, current_user)
    return StreamingResponse(
        stream_backup(backup),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{backup.filename}"',
            "Cache-Control": "no-store",
            # Keeps GZipMiddleware from compressing photos that are compressed already.
            "Content-Encoding": "identity",
        },
    )


@router.post("/restore", response_model=RestoreStarted, status_code=status.HTTP_201_CREATED)
async def start_restore(data: RestoreStart, current_user: CurrentUser) -> RestoreStarted:
    await rate_limit_by_user(current_user.id, "restore", max_requests=10, window_seconds=300)
    try:
        upload_id = await run_in_threadpool(RestoreUpload(current_user.id).start, data.size)
    except CodedValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "BACKUP_INVALID") from e
    return RestoreStarted(upload_id=upload_id, chunk_size=CHUNK_SIZE)


@router.put("/restore/{upload_id}/content", response_model=RestoreProgress)
async def upload_restore_chunk(
    upload_id: UUID,
    request: Request,
    current_user: CurrentUser,
    offset: Annotated[int, Query(ge=0)],
) -> RestoreProgress:
    chunk = bytearray()
    try:
        async for part in request.stream():
            chunk += part
            if len(chunk) > CHUNK_SIZE:
                raise BackupUploadError()
        received = await run_in_threadpool(
            RestoreUpload(current_user.id).write, upload_id, offset, bytes(chunk)
        )
    except CodedValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "BACKUP_INVALID") from e
    return RestoreProgress(received=received)


@router.get("/restore/{upload_id}", response_model=RestorePreview)
async def preview_restore(
    upload_id: UUID, db: DbSession, current_user: CurrentUser
) -> RestorePreview:
    try:
        path = RestoreUpload(current_user.id).path(upload_id)
        summary = await summarize(db, current_user.id, path)
    except CodedValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "BACKUP_INVALID") from e
    items, outfits = [
        await db.scalar(
            select(func.count()).select_from(model).where(model.user_id == current_user.id)
        )
        for model in (ClothingItem, Outfit)
    ]
    return RestorePreview(
        backup=BackupContent.model_validate(summary),
        current=ContentCount(items=items or 0, outfits=outfits or 0),
        new=ContentCount(items=summary.new_items, outfits=summary.new_outfits),
    )


@router.post("/restore/{upload_id}/apply", response_model=RestoreResult)
async def apply_restore(
    upload_id: UUID, data: RestoreApply, db: DbSession, current_user: CurrentUser
) -> RestoreResult:
    user_id = current_user.id
    upload = RestoreUpload(user_id)
    added = None
    try:
        path = upload.path(upload_id)
        if data.mode == "merge":
            plan = await add_from_backup(db, user_id, path)
            added = ContentCount(items=plan.new_items, outfits=plan.new_outfits)
        else:
            await replace_with_backup(db, user_id, path)
    except CodedValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "BACKUP_INVALID") from e
    await run_in_threadpool(upload.discard)
    return RestoreResult(added=added)


@router.delete("/restore", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_restore(current_user: CurrentUser) -> None:
    await run_in_threadpool(RestoreUpload(current_user.id).discard)
