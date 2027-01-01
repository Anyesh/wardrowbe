from app.models.item import ItemStatus
from app.services.image_service import ImageService
from app.workers.db import get_db_session
from app.workers.image_job import ImagePaths, run_image_job


async def remove_item_background_job(
    ctx: dict, item_id: str, bg_color_hex: str, *, final_status: str = ItemStatus.ready
) -> dict:
    hex_color = bg_color_hex.lstrip("#")
    bg_color = tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))

    async def remove(paths: ImagePaths) -> dict:
        service = ImageService()
        return await service.run_photo_write(
            lambda: service.remove_background(
                paths["image_path"], paths["original_image_path"], bg_color
            )
        )

    return await run_image_job(
        get_db_session(ctx), ctx, item_id, final_status, "Background removal", remove
    )
