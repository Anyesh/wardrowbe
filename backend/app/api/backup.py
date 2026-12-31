from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.database import DbSession
from app.models.user import User
from app.services.backup_service import collect_backup, stream_backup
from app.utils.auth import get_current_user
from app.utils.rate_limit import rate_limit_by_user

router = APIRouter(prefix="/users/me/backup", tags=["Backup"])


@router.get("", response_class=StreamingResponse)
async def download_backup(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> StreamingResponse:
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
