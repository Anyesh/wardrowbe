import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, and_, case, func, literal, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import attributes, selectinload

from app.models.item import (
    TAG_COLUMNS,
    ClothingItem,
    ItemHistory,
    ItemStatus,
    ProcessingKind,
    TaggingStatus,
    WashHistory,
)
from app.schemas.item import (
    DEFAULT_WASH_INTERVALS,
    USER_TAG_KEYS,
    ItemCreate,
    ItemFilter,
    ItemFilterFields,
    ItemUpdate,
)
from app.utils.errors import Coded
from app.utils.garment_vocabulary import TYPES
from app.utils.tag_validation import normalize_tag_edits
from app.workers.queues import IMAGE_PROCESSING_KINDS

# Values the AI fills in that can also be changed on the item itself rather than inside tags.
_EDITABLE_ITEM_FIELDS = ("type", "subtype", "primary_color", "colors")
IMAGE_PATH_COLUMNS = (
    ClothingItem.image_path,
    ClothingItem.medium_path,
    ClothingItem.thumbnail_path,
    ClothingItem.original_image_path,
)
_PLURAL_ENDING = re.compile(r"(?<=ss|sh|ch)es$|(?<=[xz])es$|(?<=[^s])s$", re.IGNORECASE)
# Chinese and Japanese put no space between words, so any character there can end one.
_WORD_START = r"(?:\m|[\u3040-\u30ff\u3400-\u9fff])"
_MATCHED_ANYWHERE = (ClothingItem.name, ClothingItem.brand, ClothingItem.type, ClothingItem.notes)
_MATCHED_BY_WORD = func.lower(
    func.concat_ws(
        " ",
        *_MATCHED_ANYWHERE,
        ClothingItem.subtype,
        ClothingItem.primary_color,
        func.array_to_string(ClothingItem.colors, " "),
        ClothingItem.pattern,
        ClothingItem.material,
        func.array_to_string(ClothingItem.style, " "),
        ClothingItem.formality,
        func.array_to_string(ClothingItem.season, " "),
        ClothingItem.tags["fit"].astext,
        ClothingItem.ai_description,
    )
)


def _singular(word: str) -> str:
    # "shorts" and "tights" are garments of their own, not several of a "short" or a "tight".
    if len(word) <= 3 or word.lower() in TYPES:
        return word
    return _PLURAL_ENDING.sub("", word)


def _matches_word(word: str) -> ColumnElement[bool]:
    term = _singular(word)
    pattern = _WORD_START + re.escape(term).replace(r"\-", r"[-\s]")
    if term.lower() in TYPES:
        # Descriptions often say "suitable" or "tied", which are not a suit or a tie.
        pattern += "(?:e?s)?(?![a-z])"
    return or_(
        *(column.icontains(word, autoescape=True) for column in _MATCHED_ANYWHERE),
        _MATCHED_BY_WORD.regexp_match(func.lower(pattern)),
    )


def status_unless_archived(status: ItemStatus):
    status_type = ClothingItem.__table__.c.status.type
    return case(
        (ClothingItem.is_archived.is_(True), literal(ItemStatus.archived, status_type)),
        else_=literal(status, status_type),
    )


@dataclass(frozen=True)
class ImageJobClaim:
    job_id: str
    prior_status: ItemStatus
    prior_kind: str | None
    final_status: ItemStatus


class TagVocabularyError(Coded, ValueError):
    """A tag value outside its vocabulary that the item did not already have."""

    code = "INVALID_TAG_VALUE"


def _keep_colours_in_step(update_data: dict, incoming: dict, current: dict, existing: dict) -> None:
    """Make a colour change sent at either level reach both, and the colour list.

    The item keeps its colours twice (the primary_color and colors columns, and the same keys in
    the tags JSON), and suggestions read `colors`. A client that sends only a new primary colour
    would otherwise leave the list, and the JSON, describing the old one.
    """
    if "colors" in update_data and "colors" not in incoming:
        incoming["colors"] = update_data["colors"]
    if "primary_color" in update_data and "primary_color" not in incoming:
        incoming["primary_color"] = update_data["primary_color"]
    elif "primary_color" in incoming and "primary_color" not in update_data:
        update_data["primary_color"] = incoming["primary_color"]

    new_primary = update_data.get("primary_color")
    old_primary = (
        current["primary_color"]
        or existing.get("primary_color")
        or (current["colors"] or [None])[0]
    )
    if (
        new_primary
        # "unknown" is how a client hands the primary back to the AI; it is not a colour.
        and new_primary != "unknown"
        and new_primary != old_primary
        and "colors" not in update_data
        and "colors" not in incoming
    ):
        # The new primary goes first and replaces the old one; the other colours stay.
        rest = [c for c in (current["colors"] or []) if c not in (old_primary, new_primary)]
        update_data["colors"] = [new_primary, *rest]
        incoming["colors"] = update_data["colors"]
    elif "colors" in incoming and "colors" not in update_data:
        update_data["colors"] = incoming["colors"]


def _handed_back_to_the_ai(update_data: dict, incoming: dict, edited: list[str]) -> set[str]:
    """Keys the person gave up on, which analysis may fill again.

    "unknown" is how the form says "don't know" for the type (which cannot be empty) and the
    primary colour; a subtype dropped because the type changed was the old type's.
    """
    keys = set()
    if update_data.get("type") == "unknown":
        keys.add("type")
    if "unknown" in (update_data.get("primary_color"), incoming.get("primary_color")):
        keys.add("primary_color")
    if "subtype" in update_data and not update_data["subtype"] and "type" in edited:
        keys.add("subtype")
    return keys


def _predates_last_wash(worn_at: date | ColumnElement[date]) -> ColumnElement[bool]:
    return and_(ClothingItem.last_washed_at.is_not(None), ClothingItem.last_washed_at > worn_at)


class ItemService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_id(self, item_id: UUID, user_id: UUID) -> ClothingItem | None:
        result = await self.db.execute(
            select(ClothingItem)
            .where(and_(ClothingItem.id == item_id, ClothingItem.user_id == user_id))
            .options(selectinload(ClothingItem.additional_images))
        )
        return result.scalar_one_or_none()

    async def get_ready_item_count(self, user_id: UUID) -> int:
        result = await self.db.execute(
            select(func.count())
            .select_from(ClothingItem)
            .where(
                and_(
                    ClothingItem.user_id == user_id,
                    ClothingItem.status == ItemStatus.ready,
                    ClothingItem.is_archived.is_(False),
                )
            )
        )
        return result.scalar() or 0

    def _build_filter_clauses(self, user_id: UUID, filters: ItemFilterFields) -> list:
        clauses = [
            ClothingItem.user_id == user_id,
            ClothingItem.is_archived == filters.is_archived,
        ]

        if filters.type:
            clauses.append(ClothingItem.type == filters.type)
        if filters.subtype:
            clauses.append(ClothingItem.subtype == filters.subtype)
        if filters.status:
            clauses.append(ClothingItem.status == filters.status)
        if filters.tagging_status:
            clauses.append(ClothingItem.tagging_status == filters.tagging_status)
        if filters.favorite is not None:
            clauses.append(ClothingItem.favorite == filters.favorite)
        if filters.colors:
            clauses.append(ClothingItem.colors.overlap(filters.colors))
        if filters.needs_wash is not None:
            clauses.append(ClothingItem.needs_wash == filters.needs_wash)
        clauses.extend(_matches_word(word) for word in (filters.search or "").split())

        return clauses

    async def get_list(
        self,
        user_id: UUID,
        filters: ItemFilter,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[ClothingItem], int]:
        query = (
            select(ClothingItem)
            .where(*self._build_filter_clauses(user_id, filters))
            .options(selectinload(ClothingItem.additional_images))
        )

        # Get total count
        count_query = select(func.count()).select_from(query.subquery())
        total_result = await self.db.execute(count_query)
        total = total_result.scalar() or 0

        # Sorting
        sort_columns = {
            "created_at": ClothingItem.created_at,
            "last_worn": ClothingItem.last_worn_at,
            "wear_count": ClothingItem.wear_count,
            "name": ClothingItem.name,
            "type": ClothingItem.type,
        }
        sort_col = sort_columns.get(filters.sort_by or "", ClothingItem.created_at)
        if filters.sort_order == "asc":
            query = query.order_by(sort_col.asc().nulls_last(), ClothingItem.id.asc())
        else:
            query = query.order_by(sort_col.desc().nulls_last(), ClothingItem.id.asc())
        query = query.offset((page - 1) * page_size).limit(page_size)

        result = await self.db.execute(query)
        items = list(result.scalars().all())

        return items, total

    async def get_ids_by_filter(
        self,
        user_id: UUID,
        filters: ItemFilterFields | None = None,
        excluded_ids: list[UUID] | None = None,
        after_id: UUID | None = None,
        limit: int | None = None,
    ) -> list[UUID]:
        query = select(ClothingItem.id).where(
            *self._build_filter_clauses(user_id, filters or ItemFilterFields())
        )

        if excluded_ids:
            query = query.where(ClothingItem.id.notin_(excluded_ids))

        if after_id is not None:
            query = query.where(ClothingItem.id > after_id)

        # invariant: a capped bulk action resumes with after_id, so the order
        # has to be total and stable across requests. id is the only column
        # here that is both unique and never rewritten by an action mid-walk.
        query = query.order_by(ClothingItem.id.asc())

        if limit is not None:
            query = query.limit(limit)

        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def find_duplicate_by_hash(
        self,
        user_id: UUID,
        image_hash: str,
        threshold: int = 8,
    ) -> ClothingItem | None:
        # For exact duplicate detection (same hash). An archived copy that is restored can leave
        # two items with the hash, and either one answers the question.
        result = await self.db.execute(
            select(ClothingItem)
            .where(
                and_(
                    ClothingItem.user_id == user_id,
                    ClothingItem.image_hash == image_hash,
                    ClothingItem.is_archived.is_(False),
                )
            )
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def find_by_upload_key(
        self,
        user_id: UUID,
        upload_key: str,
    ) -> ClothingItem | None:
        # additional_images is eager-loaded because callers pass the result
        # straight to ItemResponse.model_validate(), which touches it
        # synchronously - a lazy load there crashes with MissingGreenlet.
        result = await self.db.execute(
            select(ClothingItem)
            .where(
                and_(
                    ClothingItem.user_id == user_id,
                    ClothingItem.upload_key == upload_key,
                )
            )
            .options(selectinload(ClothingItem.additional_images))
        )
        return result.scalar_one_or_none()

    async def create(
        self,
        user_id: UUID,
        item_data: ItemCreate,
        image_paths: dict[str, str],
        upload_key: str | None = None,
    ) -> ClothingItem:
        # Build tags dict
        tags = {}
        if item_data.tags:
            tags = item_data.tags.model_dump(exclude_none=True)

        # Create item
        item = ClothingItem(
            user_id=user_id,
            image_path=image_paths["image_path"],
            thumbnail_path=image_paths.get("thumbnail_path"),
            medium_path=image_paths.get("medium_path"),
            image_hash=image_paths.get("image_hash"),
            type=item_data.type,
            subtype=item_data.subtype,
            tags=tags,
            colors=item_data.colors or [],
            primary_color=item_data.primary_color,
            status=ItemStatus.processing,  # AI analysis will update to ready
            upload_key=upload_key,
            name=item_data.name,
            brand=item_data.brand,
            notes=item_data.notes,
            purchase_date=item_data.purchase_date,
            purchase_price=item_data.purchase_price,
            secondhand=item_data.secondhand,
            favorite=item_data.favorite,
        )

        self.db.add(item)
        await self.db.flush()
        await self.db.refresh(item, ["additional_images"])
        return item

    async def update(self, item: ClothingItem, item_data: ItemUpdate) -> ClothingItem:
        update_data = item_data.model_dump(exclude_unset=True)
        # A NOT NULL flag: null from a client means "no change", not "clear".
        if update_data.get("secondhand", False) is None:
            del update_data["secondhand"]

        # A null (or empty) tags object means "no change". Clearing one tag is a null
        # *inside* the object; writing None for the whole thing would wipe every tag, the
        # AI confidence and the user-owned keys.
        incoming = update_data.pop("tags", None) or {}
        if not isinstance(incoming, dict):
            incoming = incoming.model_dump(exclude_unset=True)
        # Maintained below; a client cannot set or clear it.
        incoming.pop("user_edited_keys", None)

        if incoming or any(field in update_data for field in _EDITABLE_ITEM_FIELDS):
            # Re-read under a row lock and compare against that, not against `item`, which was
            # loaded before the lock: a re-analysis committing in between would otherwise be
            # overwritten without the person's change being recorded. Selecting columns still
            # locks the row until the caller commits.
            locked = (
                await self.db.execute(
                    select(
                        ClothingItem.tags,
                        ClothingItem.type,
                        ClothingItem.subtype,
                        ClothingItem.primary_color,
                        ClothingItem.colors,
                    )
                    .where(ClothingItem.id == item.id)
                    .with_for_update()
                )
            ).one()
            existing = dict(locked.tags or {})
            current = {
                "type": locked.type,
                "subtype": locked.subtype,
                "primary_color": locked.primary_color,
                "colors": locked.colors,
            }

            # Checked before the reorder below, which writes a list the client never sent.
            client_sent_colors = "colors" in update_data or "colors" in incoming
            _keep_colours_in_step(update_data, incoming, current, existing)
            try:
                incoming.update(normalize_tag_edits(incoming, existing))
            except ValueError as e:
                raise TagVocabularyError(str(e)) from e

            # What the AI produced and the person changed, so "re-analyse and replace" can keep
            # it. Only real changes count: a client may resend fields it did not change.
            edited = [
                field
                for field in _EDITABLE_ITEM_FIELDS
                if field in update_data and update_data[field] != current[field]
            ]

            # Merge rather than replace: the tags JSONB also holds user-owned
            # keys (size, care_instructions, source_url) that a partial update
            # does not mention. An explicit null clears that one key.
            merged = dict(existing)
            for key, val in incoming.items():
                if val is None:
                    merged.pop(key, None)
                else:
                    merged[key] = val
            edited += [
                key
                for key, val in incoming.items()
                if key not in USER_TAG_KEYS and existing.get(key) != val
            ]
            if not client_sent_colors:
                edited = [key for key in edited if key != "colors"]
            unlocked = _handed_back_to_the_ai(update_data, incoming, edited)
            keys = [
                key
                for key in dict.fromkeys([*existing.get("user_edited_keys", []), *edited])
                if key not in unlocked
            ]
            if keys:
                merged["user_edited_keys"] = keys
            else:
                merged.pop("user_edited_keys", None)
            if incoming or edited or unlocked:
                update_data["tags"] = merged

        for field, value in update_data.items():
            setattr(item, field, value)

        if "tags" in update_data:
            attributes.flag_modified(item, "tags")
            # Mirror from what the caller sent, not from the merged result, so
            # clearing a tag also clears its column instead of leaving it stale.
            for column in TAG_COLUMNS:
                if column in incoming:
                    setattr(item, column, incoming[column])

        await self.db.flush()
        # Re-fetch with eager loading to ensure relationships are properly loaded
        result = await self.get_by_id(item.id, item.user_id)
        return result  # type: ignore[return-value]

    async def mark_pending(self, item: ClothingItem, *, set_ready: bool = False) -> ClothingItem:
        if set_ready:
            item.status = ItemStatus.ready
        item.tagging_status = TaggingStatus.pending
        item.tagged_by = None
        item.tagged_at = None
        await self.db.flush()
        result = await self.get_by_id(item.id, item.user_id)
        return result  # type: ignore[return-value]

    async def claim_error_item_for_retry(
        self, item_id: UUID, cooldown_seconds: int
    ) -> tuple[str | None, int | None]:
        """Atomically claim a failed item for retry if its cooldown has elapsed.

        A single conditional UPDATE, not read-then-write: this is the only way
        two concurrent retry requests for the same item can't both pass the
        cooldown check and double-enqueue. Returns (job_id, None) on success.
        On failure, returns (None, retry_after_seconds) only if the item is
        still genuinely `error` and cooling down; returns (None, None) if the
        item isn't `error` at all (a concurrent request already claimed it, or
        it moved on some other way) - that case is not a cooldown and callers
        must not report one.
        """
        new_job_id = str(uuid4())
        cutoff = datetime.now(UTC) - timedelta(seconds=cooldown_seconds)
        result = await self.db.execute(
            update(ClothingItem)
            .where(
                ClothingItem.id == item_id,
                ClothingItem.status == ItemStatus.error,
                or_(
                    ClothingItem.ai_failed_at.is_(None),
                    ClothingItem.ai_failed_at < cutoff,
                ),
            )
            .values(
                status=ItemStatus.processing,
                ai_started_at=None,
                ai_job_id=new_job_id,
                processing_kind=None,
            )
            .returning(ClothingItem.id)
        )
        if result.first() is not None:
            return new_job_id, None

        recheck = await self.db.execute(
            select(ClothingItem.status, ClothingItem.ai_failed_at).where(ClothingItem.id == item_id)
        )
        row = recheck.first()
        if row is None or row.status != ItemStatus.error or row.ai_failed_at is None:
            return None, None

        retry_after = (row.ai_failed_at + timedelta(seconds=cooldown_seconds)) - datetime.now(UTC)
        return None, max(int(retry_after.total_seconds()), 1)

    async def release_failed_claim(self, item_id: UUID, job_id: str) -> None:
        """Compensating rollback for a claim whose enqueue attempt failed.

        Guarded on the specific job_id this claim assigned, so it can never
        clobber a row a concurrent process has since changed. Deliberately
        does not touch ai_failed_at: this is a queue-infrastructure failure,
        not a fresh AI failure, and the prior cooldown had already elapsed for
        the claim to have succeeded in the first place.
        """
        await self.db.execute(
            update(ClothingItem)
            .where(
                ClothingItem.id == item_id,
                ClothingItem.status == ItemStatus.processing,
                ClothingItem.ai_job_id == job_id,
            )
            .values(status=ItemStatus.error)
        )

    async def lock_image_paths(self, item_id: UUID) -> dict[str, str | None] | None:
        """Lock the item and return its image paths, or None while an image job owns them."""
        row = (
            await self.db.execute(
                select(ClothingItem.status, ClothingItem.processing_kind, *IMAGE_PATH_COLUMNS)
                .where(ClothingItem.id == item_id)
                .with_for_update()
            )
        ).one()
        paths = row._asdict()
        status, kind = paths.pop("status"), paths.pop("processing_kind")
        if status == ItemStatus.processing and kind in IMAGE_PROCESSING_KINDS:
            return None
        return paths

    async def claim_for_image_job(
        self, item_id: UUID, user_id: UUID, kind: ProcessingKind
    ) -> ImageJobClaim | None:
        """Claim an idle item for a rotate or background-removal job.

        Idle means ready, failed, or left `processing` by an image job that never
        got queued. The status the job finishes on is decided here: a tagging
        failure (`error` with no kind) stays `error` so its retry is not lost.
        The caller commits before enqueueing and releases the claim if that fails.
        """
        row = (
            await self.db.execute(
                select(ClothingItem.status, ClothingItem.processing_kind)
                .where(
                    ClothingItem.id == item_id,
                    ClothingItem.user_id == user_id,
                    ClothingItem.is_archived.is_(False),
                    or_(
                        ClothingItem.status.in_([ItemStatus.ready, ItemStatus.error]),
                        and_(
                            ClothingItem.status == ItemStatus.processing,
                            ClothingItem.ai_job_id.is_(None),
                            ClothingItem.processing_kind.in_(IMAGE_PROCESSING_KINDS),
                        ),
                    ),
                )
                .with_for_update()
            )
        ).first()
        if row is None:
            return None

        tagging_failed = row.status == ItemStatus.error and row.processing_kind is None
        claim = ImageJobClaim(
            job_id=str(uuid4()),
            prior_status=row.status,
            prior_kind=row.processing_kind,
            final_status=ItemStatus.error if tagging_failed else ItemStatus.ready,
        )
        await self.db.execute(
            update(ClothingItem)
            .where(ClothingItem.id == item_id)
            .values(
                status=ItemStatus.processing,
                processing_kind=kind,
                ai_started_at=None,
                ai_job_id=claim.job_id,
            )
        )
        return claim

    async def release_image_job_claim(self, item_id: UUID, claim: ImageJobClaim) -> None:
        await self.db.execute(
            update(ClothingItem)
            .where(ClothingItem.id == item_id, ClothingItem.ai_job_id == claim.job_id)
            .values(
                status=status_unless_archived(claim.prior_status),
                processing_kind=case(
                    (ClothingItem.is_archived.is_(True), None), else_=claim.prior_kind
                ),
                ai_job_id=None,
            )
        )

    async def claim_error_items_for_retry(
        self, item_ids: list[UUID], cooldown_seconds: int
    ) -> tuple[dict[UUID, str], dict[UUID, int]]:
        """Batched version of claim_error_item_for_retry - one round trip.

        Returns (claimed, cooling_down): claimed maps item_id to its new job_id
        for items successfully claimed; cooling_down maps item_id to
        retry_after_seconds for candidates still genuinely `error` and within
        cooldown. An id absent from both raced to a different status entirely
        and is not this method's concern - the caller no longer owns it.
        """
        if not item_ids:
            return {}, {}

        cutoff = datetime.now(UTC) - timedelta(seconds=cooldown_seconds)
        # One statement claims every eligible row in the batch - a per-item loop
        # here would reopen the exact per-row round-trip cost a prior review
        # round rejected. gen_random_uuid() (built into Postgres 13+) assigns a
        # distinct job_id per claimed row without a client round trip.
        result = await self.db.execute(
            update(ClothingItem)
            .where(
                ClothingItem.id.in_(item_ids),
                ClothingItem.status == ItemStatus.error,
                or_(
                    ClothingItem.ai_failed_at.is_(None),
                    ClothingItem.ai_failed_at < cutoff,
                ),
            )
            .values(
                status=ItemStatus.processing,
                ai_started_at=None,
                ai_job_id=text("gen_random_uuid()::text"),
                processing_kind=None,
            )
            .returning(ClothingItem.id, ClothingItem.ai_job_id)
        )
        claimed: dict[UUID, str] = {row.id: row.ai_job_id for row in result.all()}

        unclaimed_ids = [item_id for item_id in item_ids if item_id not in claimed]
        cooling_down: dict[UUID, int] = {}
        if unclaimed_ids:
            recheck = await self.db.execute(
                select(ClothingItem.id, ClothingItem.status, ClothingItem.ai_failed_at).where(
                    ClothingItem.id.in_(unclaimed_ids)
                )
            )
            for row in recheck.all():
                if row.status == ItemStatus.error and row.ai_failed_at is not None:
                    retry_after = (
                        row.ai_failed_at + timedelta(seconds=cooldown_seconds)
                    ) - datetime.now(UTC)
                    cooling_down[row.id] = max(int(retry_after.total_seconds()), 1)

        return claimed, cooling_down

    async def delete(self, item: ClothingItem) -> None:
        await self.db.delete(item)
        await self.db.flush()

    async def archive(
        self,
        item: ClothingItem,
        reason: str | None = None,
    ) -> ClothingItem:
        item.is_archived = True
        item.archived_at = datetime.now(UTC)
        item.archive_reason = reason
        item.status = ItemStatus.archived
        item.processing_kind = None
        item.ai_job_id = None
        item.ai_started_at = None
        await self.db.flush()
        # Re-fetch with eager loading to ensure relationships are properly loaded
        result = await self.get_by_id(item.id, item.user_id)
        return result  # type: ignore[return-value]

    async def restore(self, item: ClothingItem) -> ClothingItem:
        item.is_archived = False
        item.archived_at = None
        item.archive_reason = None
        item.status = ItemStatus.ready
        await self.db.flush()
        # Re-fetch with eager loading to ensure relationships are properly loaded
        result = await self.get_by_id(item.id, item.user_id)
        return result  # type: ignore[return-value]

    async def log_wear(
        self,
        item: ClothingItem,
        worn_at: date,
        occasion: str | None = None,
        notes: str | None = None,
        outfit_id: UUID | None = None,
    ) -> ItemHistory:
        [history] = await self.record_wears(
            item.user_id, [item.id], worn_at, occasion=occasion, notes=notes, outfit_id=outfit_id
        )
        return history

    # Every wear, logged on an item or by wearing an outfit, goes through here so that the
    # counters, wash tracking and the item's wear history cannot disagree.
    async def record_wears(
        self,
        user_id: UUID,
        item_ids: list[UUID],
        worn_at: date,
        *,
        occasion: str | None = None,
        notes: str | None = None,
        outfit_id: UUID | None = None,
    ) -> list[ItemHistory]:
        result = await self.db.execute(
            select(ClothingItem).where(
                ClothingItem.id.in_(item_ids), ClothingItem.user_id == user_id
            )
        )
        histories = []
        for item in result.scalars().all():
            effective_interval = (
                item.wash_interval
                if item.wash_interval is not None
                else DEFAULT_WASH_INTERVALS.get(item.type, 3)
            )
            since_wash = case((_predates_last_wash(worn_at), 0), else_=1)
            # Updated in SQL so that concurrent wears both count, and last_worn_at only moves
            # forward when an older wear is logged late.
            await self.db.execute(
                update(ClothingItem)
                .where(ClothingItem.id == item.id)
                .values(
                    wear_count=ClothingItem.wear_count + 1,
                    last_worn_at=func.greatest(
                        func.coalesce(ClothingItem.last_worn_at, worn_at), worn_at
                    ),
                    wears_since_wash=ClothingItem.wears_since_wash + since_wash,
                    needs_wash=ClothingItem.wears_since_wash + since_wash >= effective_interval,
                )
            )
            history = ItemHistory(
                item_id=item.id,
                outfit_id=outfit_id,
                worn_at=worn_at,
                occasion=occasion,
                notes=notes,
            )
            self.db.add(history)
            histories.append(history)
            self.db.expire(item)
        await self.db.flush()
        return histories

    async def undo_outfit_wears(self, user_id: UUID, outfit_id: UUID) -> None:
        result = await self.db.execute(
            select(ItemHistory, ClothingItem, _predates_last_wash(ItemHistory.worn_at))
            .join(ClothingItem, ClothingItem.id == ItemHistory.item_id)
            .where(ItemHistory.outfit_id == outfit_id, ClothingItem.user_id == user_id)
            .with_for_update(of=ClothingItem)
            .execution_options(populate_existing=True)
        )
        rows = result.all()
        for history, _item, _washed_out in rows:
            await self.db.delete(history)
        await self.db.flush()

        for history, item, washed_out in rows:
            # last_washed_at only moves forward, so the latest wash logged on that date is the
            # last one that reset the counter.
            last_reset = await self.db.scalar(
                select(func.max(WashHistory.created_at)).where(
                    WashHistory.item_id == item.id,
                    WashHistory.washed_at == item.last_washed_at,
                )
            )
            counted_since_wash = not washed_out and (
                last_reset is None or history.created_at > last_reset
            )
            effective_interval = (
                item.wash_interval
                if item.wash_interval is not None
                else DEFAULT_WASH_INTERVALS.get(item.type, 3)
            )
            item.wear_count = max(item.wear_count - 1, 0)
            if counted_since_wash and item.wears_since_wash > 0:
                tipped_wash = item.wears_since_wash >= effective_interval
                item.wears_since_wash -= 1
                if tipped_wash and item.wears_since_wash < effective_interval:
                    item.needs_wash = False
            if item.last_worn_at == history.worn_at:
                item.last_worn_at = await self.db.scalar(
                    select(func.max(ItemHistory.worn_at)).where(ItemHistory.item_id == item.id)
                )
        await self.db.flush()

    async def log_wash(
        self,
        item: ClothingItem,
        washed_at: date,
        method: str | None = None,
        notes: str | None = None,
    ) -> WashHistory:
        wash = WashHistory(
            item_id=item.id,
            washed_at=washed_at,
            method=method,
            notes=notes,
        )
        self.db.add(wash)

        if item.last_washed_at is None or washed_at >= item.last_washed_at:
            item.wears_since_wash = 0
            item.last_washed_at = washed_at
            item.needs_wash = False

        await self.db.flush()
        await self.db.refresh(wash)
        return wash

    async def get_wash_history(
        self,
        item_id: UUID,
        limit: int = 10,
    ) -> list[WashHistory]:
        result = await self.db.execute(
            select(WashHistory)
            .where(WashHistory.item_id == item_id)
            .order_by(WashHistory.washed_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def get_wear_history(
        self,
        item_id: UUID,
        limit: int = 10,
    ) -> list[ItemHistory]:
        result = await self.db.execute(
            select(ItemHistory)
            .where(ItemHistory.item_id == item_id)
            .order_by(ItemHistory.worn_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def get_wear_stats(self, item: ClothingItem, user_today: date) -> dict:
        # Days since last worn
        days_since_last_worn = None
        if item.last_worn_at:
            days_since_last_worn = (user_today - item.last_worn_at).days

        # Get all wear history for this item
        result = await self.db.execute(
            select(ItemHistory)
            .where(ItemHistory.item_id == item.id)
            .order_by(ItemHistory.worn_at.desc())
        )
        history = list(result.scalars().all())

        # Average wears per month (over last 6 months)
        six_months_ago = user_today - timedelta(days=180)
        recent_wears = [h for h in history if h.worn_at >= six_months_ago]
        avg_per_month = round(len(recent_wears) / 6, 1) if recent_wears else 0

        # Wear by month (last 6 months)
        wear_by_month: dict[str, int] = {}
        for i in range(5, -1, -1):
            d = user_today - timedelta(days=30 * i)
            key = d.strftime("%Y-%m")
            wear_by_month[key] = 0
        for h in recent_wears:
            key = h.worn_at.strftime("%Y-%m")
            if key in wear_by_month:
                wear_by_month[key] += 1

        # Wear by day of week
        day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        wear_by_day = dict.fromkeys(day_names, 0)
        for h in history:
            wear_by_day[day_names[h.worn_at.weekday()]] += 1

        # Most common occasion
        occasions = [h.occasion for h in history if h.occasion]
        most_common_occasion = Counter(occasions).most_common(1)[0][0] if occasions else None

        return {
            "total_wears": item.wear_count,
            "days_since_last_worn": days_since_last_worn,
            "average_wears_per_month": avg_per_month,
            "wear_by_month": wear_by_month,
            "wear_by_day_of_week": wear_by_day,
            "most_common_occasion": most_common_occasion,
        }

    async def get_item_types(self, user_id: UUID) -> list[dict]:
        result = await self.db.execute(
            select(ClothingItem.type, func.count(ClothingItem.id).label("count"))
            .where(
                and_(
                    ClothingItem.user_id == user_id,
                    ClothingItem.is_archived == False,  # noqa: E712
                )
            )
            .group_by(ClothingItem.type)
            .order_by(func.count(ClothingItem.id).desc())
        )
        return [{"type": row.type, "count": row.count} for row in result.all()]

    async def get_color_distribution(self, user_id: UUID) -> list[dict]:
        result = await self.db.execute(
            select(
                func.unnest(ClothingItem.colors).label("color"),
                func.count().label("count"),
            )
            .where(
                and_(
                    ClothingItem.user_id == user_id,
                    ClothingItem.is_archived == False,  # noqa: E712
                )
            )
            .group_by("color")
            .order_by(func.count().desc())
        )
        return [{"color": row.color, "count": row.count} for row in result.all()]
