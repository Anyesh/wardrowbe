import asyncio
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from arq import Retry
from sqlalchemy import select, update
from sqlalchemy.orm import joinedload

from app.config import get_settings
from app.models.item import (
    TAG_COLUMNS,
    ClothingItem,
    ItemStatus,
    TaggedBy,
    TaggingStatus,
)
from app.models.preference import UserPreference
from app.models.user import User
from app.services.ai_service import (
    AIDisabledError,
    AIService,
    ClothingTags,
    repeats_identically,
)
from app.services.item_service import status_unless_archived
from app.services.object_store import ObjectStore, get_object_store
from app.utils.errors import Coded
from app.utils.locale import DEFAULT_LOCALE
from app.workers.db import get_db_session
from app.workers.queues import WORKER_MAX_TRIES

logger = logging.getLogger(__name__)


# Margin left below job_timeout so the in-job call budget always fires before
# arq's own kill (which does not retry - see _tagging_call_budget).
CALL_BUDGET_MARGIN_SECONDS = 30
MIN_CALL_BUDGET_SECONDS = 30


class ItemVanishedError(Exception):
    """The item row is not visible to this worker's connection.

    Almost always means the producing request has not committed yet, so the job
    must be retried rather than dropped: returning here would leave the item
    stuck in `processing` until the stale sweep condemns it.
    """


def _is_final_attempt(ctx: dict) -> bool:
    return int(ctx.get("job_try") or 1) >= WORKER_MAX_TRIES


def retry_delay_seconds(ctx: dict) -> int:
    # Exponential, so a provider that is rate limiting or restarting gets room to
    # recover instead of being hit again immediately.
    return min(2 ** int(ctx.get("job_try") or 1) * 5, 120)


def worker_job_timeout_seconds() -> int:
    settings = get_settings()
    return max(settings.ai_timeout * settings.ai_max_retries + 60, 600)


def _tagging_call_budget(ai_service: AIService) -> float:
    # No fixed formula bounds the real worst case (per-user endpoint count is
    # unknowable at import time), so this is an upper bound clamped to
    # job_timeout, not an exact figure - it deliberately omits inter-retry
    # backoff sleeps. What matters is that it always fires before arq's own
    # job_timeout kill, since that kill does not retry the job at all.
    settings = get_settings()
    endpoint_count = len(getattr(ai_service, "_endpoints", None) or [None])
    raw = endpoint_count * settings.ai_max_retries * 2 * settings.ai_timeout
    return max(
        MIN_CALL_BUDGET_SECONDS,
        min(raw, worker_job_timeout_seconds() - CALL_BUDGET_MARGIN_SECONDS),
    )


async def _read_extra_photos(store: ObjectStore, item: ClothingItem) -> list[bytes]:
    """Read optional detail photos in gallery order, skipping missing objects."""
    photos = []
    for image in sorted(
        item.additional_images, key=lambda image: (image.position, image.created_at)
    ):
        try:
            photos.append(await asyncio.to_thread(store.read, image.image_path))
        except FileNotFoundError:
            logger.warning("Missing extra photo %s of item %s", image.id, item.id)
    return photos


async def _clear_ai_started_at(ctx: dict, item_id: str) -> None:
    db = get_db_session(ctx)
    try:
        # Guarded so this only touches a row still in `processing` - a row already
        # moved to a terminal state (cancelled -> ready, or a final-attempt error)
        # must not be re-touched. Not a race guard between this attempt and the
        # next: arq only starts attempt N+1 after this write's enclosing exception
        # has propagated and the retry defer has elapsed, so there is no window
        # where two attempts' writes could interleave.
        await db.execute(
            update(ClothingItem)
            .where(ClothingItem.id == UUID(item_id), ClothingItem.status == ItemStatus.processing)
            .values(ai_started_at=None)
        )
        await db.commit()
    finally:
        await db.close()


async def clear_ai_started_at(ctx: dict, item_id: str) -> None:
    # Best-effort: this runs from an exception handler, so a failure here must
    # never replace the exception already in flight. Bounded so a failing write
    # can't hang arq's run_job wait indefinitely.
    try:
        await asyncio.wait_for(_clear_ai_started_at(ctx, item_id), timeout=5)
    except Exception:
        pass


def tags_to_item_fields(tags: ClothingTags, raw_response: str | None = None) -> dict[str, Any]:
    """Convert ClothingTags to item database fields."""
    # Build the tags JSONB object for frontend display
    tags_jsonb = {
        "colors": tags.colors or [],
        "pattern": tags.pattern,
        "material": tags.material,
        "style": tags.style or [],
        "season": tags.season or [],
        "formality": tags.formality,
        "fit": tags.fit,
    }
    if tags.logprobs_confidence is not None:
        tags_jsonb["logprobs_confidence"] = tags.logprobs_confidence

    fields = {
        "type": tags.type,
        "subtype": tags.subtype,
        "primary_color": tags.primary_color,
        "colors": tags.colors,
        "pattern": tags.pattern,
        "material": tags.material,
        "style": tags.style,
        "formality": tags.formality,
        "season": tags.season,
        "tags": tags_jsonb,  # Populate the tags JSONB field for frontend
        "ai_processed": True,
        "ai_confidence": tags.confidence,
        "ai_description": tags.description,  # Human-readable description
        "status": ItemStatus.ready,
        "tagging_status": TaggingStatus.tagged,
        "tagged_by": TaggedBy.auto,
        "tagged_at": datetime.now(UTC),
    }
    if raw_response:
        fields["ai_raw_response"] = {"raw_text": raw_response}
    if tags.unrecognized_type:
        fields.setdefault("ai_raw_response", {})["unrecognized_type"] = tags.unrecognized_type
    return fields


async def mark_item_tagging_skipped(ctx: dict, item_id: str) -> None:
    db = get_db_session(ctx)
    try:
        result = await db.execute(select(ClothingItem).where(ClothingItem.id == UUID(item_id)))
        item = result.scalar_one_or_none()
        if item and item.status == ItemStatus.processing:
            item.status = ItemStatus.archived if item.is_archived else ItemStatus.ready
            item.tagging_status = TaggingStatus.pending
            await db.commit()
    finally:
        await db.close()


MISSING_PHOTO_FAILURE = {
    "error": "Image not found",
    "error_code": "IMAGE_FILE_MISSING",
    "error_params": {},
}


def _failure_code(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, Coded):
        return {"error_code": exc.code, "error_params": dict(exc.params)}
    if isinstance(exc, httpx.HTTPStatusError):
        return {"error_code": "AI_HTTP_ERROR", "error_params": {"status": exc.response.status_code}}
    if isinstance(exc, httpx.TimeoutException):
        return {"error_code": "AI_TIMEOUT", "error_params": {}}
    if isinstance(exc, httpx.DecodingError):
        return {"error_code": "AI_RESPONSE_UNUSABLE", "error_params": {}}
    if isinstance(exc, httpx.RequestError):
        return {"error_code": "AI_UNREACHABLE", "error_params": {}}
    if isinstance(exc, TimeoutError):
        return {"error_code": "ANALYSIS_TIMED_OUT", "error_params": {}}
    if isinstance(exc, AIDisabledError):
        return {"error_code": "AI_VISION_DISABLED", "error_params": {}}
    return {"error_code": "AI_ANALYSIS_FAILED", "error_params": {}}


def analysis_failure(exc: BaseException) -> dict[str, Any]:
    """Return diagnostic text and a translatable error code for a failed analysis."""
    return {"error": str(exc) or type(exc).__name__, **_failure_code(exc)}


async def update_item_status_to_error(ctx: dict, item_id: str, failure: dict[str, Any]) -> None:
    try:
        db = get_db_session(ctx)
        try:
            # Guarded: only flip status if still processing, because an orphaned job
            # (worker crash, or a job the user already cancelled) must not un-ready or
            # re-error an item the user has already moved past.
            await db.execute(
                update(ClothingItem)
                .where(
                    ClothingItem.id == UUID(item_id), ClothingItem.status == ItemStatus.processing
                )
                .values(
                    status=status_unless_archived(ItemStatus.error),
                    ai_raw_response=failure,
                    ai_failed_at=datetime.now(UTC),
                )
            )
            await db.commit()
        finally:
            await db.close()
    except Exception as e:
        logger.error(f"Failed to update item {item_id} status to error: {e}")


_NOTHING = (None, [], "", {})
_UNSET_LABEL = (None, "", "unknown")


def _ai_may_set(
    field: str, current: Any, value: Any, *, replace: bool, kept: frozenset[str]
) -> bool:
    """Whether the AI's `value` goes into `field`, given what the item holds now.

    Normally the AI only fills what is empty (an unknown type or colour counts as empty).
    On "re-analyse and replace" it overwrites its own earlier answers, but never a field
    in `kept` (the keys a person set or cleared by hand, which it never refills either)
    and never with an empty or unknown answer.
    """
    if field in kept:
        return False
    if replace:
        return value not in _NOTHING and value != "unknown"
    if field in ("type", "primary_color"):
        return not current or current == "unknown"
    return current in _NOTHING


async def tag_item_image(
    ctx: dict, item_id: str, image_path: str, replace: bool = False
) -> dict[str, Any]:
    """
    Analyze an item's image and update it with AI-generated tags.

    Args:
        ctx: arq context
        item_id: UUID of the item to tag
        image_path: Queued object key, or a full path from an older producer
        replace: overwrite the AI's earlier tags (except those a person edited) instead
            of only filling the empty ones

    Returns:
        Dict with status and tags
    """
    logger.info(f"Starting AI tagging for item {item_id}")

    if not get_settings().effective_ai_vision_enabled:
        logger.info(f"Internal vision disabled; skipping AI tagging for item {item_id}")
        await mark_item_tagging_skipped(ctx, item_id)
        return {"status": "skipped", "reason": "vision disabled", "item_id": item_id}

    try:
        # Get user's AI endpoints from preferences, and mark this attempt as started
        ai_endpoints = None
        locale = DEFAULT_LOCALE
        db = get_db_session(ctx)
        try:
            # Joined, not a second query: choosing another main photo swaps it with an extra
            # one, and a swap between two reads would send one photo twice and drop the other.
            result = await db.execute(
                select(ClothingItem)
                .options(joinedload(ClothingItem.additional_images))
                .where(ClothingItem.id == UUID(item_id))
            )
            item = result.unique().scalar_one_or_none()
            if item is None:
                raise ItemVanishedError(f"Item {item_id} not visible to worker")

            # The queued image reference predates any photo change since queueing; a background
            # removal leaves the old object behind as the backup, so existence proves nothing.
            # Prefer the database key. Older producers queued a full path, so use only its
            # owner folder and filename for the fallback.
            store = get_object_store()
            queued_key = "/".join(image_path.replace("\\", "/").split("/")[-2:])
            try:
                try:
                    image = await asyncio.to_thread(store.read, item.image_path)
                except FileNotFoundError:
                    if queued_key == item.image_path or not queued_key.startswith(
                        f"{item.user_id}/"
                    ):
                        raise
                    image = await asyncio.to_thread(store.read, queued_key)
            except FileNotFoundError:
                logger.error("Image not found for item %s: %s", item_id, item.image_path)
                await update_item_status_to_error(ctx, item_id, dict(MISSING_PHOTO_FAILURE))
                return {"status": "error", "error": "Image not found"}

            extra_images = await _read_extra_photos(store, item)

            locale_result = await db.execute(select(User.locale).where(User.id == item.user_id))
            locale = locale_result.scalar_one_or_none() or DEFAULT_LOCALE

            # Overwritten on every attempt (not set-once), so a retry's backoff wait
            # reads as "queued for retry," not "still analyzing."
            item.ai_started_at = datetime.now(UTC)
            # Cleared with it, because the pair must describe one attempt: a
            # re-analysis that kept the earlier completion would measure a
            # duration across two runs.
            item.ai_completed_at = None

            pref_result = await db.execute(
                select(UserPreference).where(UserPreference.user_id == item.user_id)
            )
            prefs = pref_result.scalar_one_or_none()
            if prefs and prefs.ai_endpoints:
                ai_endpoints = prefs.ai_endpoints
                logger.info(
                    f"Using {len(ai_endpoints)} custom AI endpoints for user {item.user_id}"
                )

            await db.commit()
        finally:
            await db.close()

        # Analyze with AI (uses custom endpoints if available)
        ai_service = AIService(endpoints=ai_endpoints)
        tags = await asyncio.wait_for(
            ai_service.analyze_image(image, locale=locale, extra_images=extra_images),
            timeout=_tagging_call_budget(ai_service),
        )

        logger.info(
            f"AI analysis complete for item {item_id}: type={tags.type}, color={tags.primary_color}"
        )

        # Update item in database
        db = get_db_session(ctx)
        try:
            result = await db.execute(
                select(ClothingItem).where(ClothingItem.id == UUID(item_id)).with_for_update()
            )
            item = result.scalar_one_or_none()

            if item is None:
                raise ItemVanishedError(f"Item {item_id} not visible to worker")

            # Unguarded by design: worst case after a cancel this backfills tags onto an
            # item the user already moved past, which is harmless (unlike the error path).
            # Update item fields - only update if user hasn't already set a value
            # Always update: ai_processed, ai_confidence, status, ai_raw_response
            # Conditionally update: type, subtype, primary_color, colors, pattern, material, style, formality, season
            ai_fields = tags_to_item_fields(tags, tags.raw_response)
            # Snapshotted once: applying tagging_status before tagged_by/tagged_at in the
            # same loop would otherwise make the guard for the later two fields see the
            # already-updated status and skip them even outside of a race.
            was_pending = item.tagging_status == TaggingStatus.pending
            # Keys the person set or cleared by hand; an empty one stays empty.
            kept = frozenset((item.tags or {}).get("user_edited_keys") or [])
            # A subtype set by hand confirms the type it belongs to.
            if replace and "subtype" in kept and item.subtype and item.type not in _UNSET_LABEL:
                kept |= {"type"}
            type_before = item.type

            for field, value in ai_fields.items():
                # An item archived before or while its analysis ran keeps its archived status.
                if field == "status" and item.is_archived:
                    value = ItemStatus.archived
                # Always update AI metadata fields (including tags JSONB and description)
                if field in (
                    "ai_processed",
                    "ai_confidence",
                    "status",
                    "ai_raw_response",
                    "ai_description",
                ):
                    setattr(item, field, value)
                elif field == "tags":
                    # Merge, do not replace. The JSONB also carries user-owned
                    # keys the model never emits (size, care_instructions,
                    # source_url). Same rule as the column guards below: the
                    # AI fills a key that is empty and never overwrites one
                    # that is set, so a manual `fit` survives re-analysis.
                    # Empty AI values are skipped, so a null cannot erase a
                    # real value.
                    merged = dict(item.tags or {})
                    # logprobs_confidence scores this run like ai_confidence does,
                    # so an earlier run's score must not survive the fill below.
                    merged.pop("logprobs_confidence", None)
                    for key, val in (value or {}).items():
                        if val in _NOTHING:
                            continue
                        if _ai_may_set(key, merged.get(key), val, replace=replace, kept=kept):
                            merged[key] = val
                    item.tags = merged
                elif field in ("tagging_status", "tagged_by", "tagged_at"):
                    if was_pending:
                        setattr(item, field, value)
                elif (
                    field == "subtype"
                    and replace
                    and item.type != type_before
                    and "subtype" not in kept
                ):
                    item.subtype = None if value in _UNSET_LABEL else value
                elif (
                    field == "primary_color"
                    and replace
                    and "colors" in kept
                    and value not in (item.colors or [])
                ):
                    continue
                elif field == "subtype" and item.type != ai_fields["type"]:
                    # A subtype only fits the type it was seen as ("crew-neck" on a T-shirt the
                    # person has since made a blouse).
                    continue
                # Content fields: fill what is empty, or replace the AI's own earlier answer
                # (see _ai_may_set); a value a person set is never touched.
                elif _ai_may_set(
                    field, getattr(item, field, None), value, replace=replace, kept=kept
                ):
                    setattr(item, field, value)

            # The primary colour must stay in the list when the AI replaced the rest of it,
            # including when the list ends up empty.
            if (
                replace
                and "colors" not in kept
                and item.primary_color not in _UNSET_LABEL
                and item.primary_color not in (item.colors or [])
            ):
                item.colors = [item.primary_color, *(item.colors or [])]

            # The guards above may have kept a user's column value while the
            # AI's went into tags; mirror the columns back so the JSONB and the
            # columns cannot disagree.
            item.tags = {
                **(item.tags or {}),
                **{
                    k: getattr(item, k)
                    for k in TAG_COLUMNS
                    if getattr(item, k) not in (None, [], "")
                },
            }

            item.ai_completed_at = datetime.now(UTC)

            await db.commit()
            logger.info(f"Updated item {item_id} with AI tags (status=ready)")

            return {
                "status": "success",
                "item_id": item_id,
                "tags": tags.model_dump(exclude={"raw_response"}),
            }

        finally:
            await db.close()

    except asyncio.CancelledError:
        # A cancelled attempt (worker shutdown, or cancel_item_analysis's abort) must
        # not touch `status` - cancel_item_analysis owns the terminal state for an
        # aborted job via its own guarded update, and marking this `error` here would
        # race it. Only clear the in-flight marker, then let the cancellation and
        # arq's own handling proceed normally.
        await clear_ai_started_at(ctx, item_id)
        raise
    except Exception as e:
        logger.exception(f"Error tagging item {item_id}: {e}")
        # Returning normally here made max_tries dead: arq books a returned value
        # as success. arq only reschedules on Retry, so a plain re-raise would
        # surface the failure but still never retry.
        if _is_final_attempt(ctx) or repeats_identically(e):
            await update_item_status_to_error(ctx, item_id, analysis_failure(e))
            raise
        await clear_ai_started_at(ctx, item_id)
        raise Retry(defer=retry_delay_seconds(ctx)) from e
