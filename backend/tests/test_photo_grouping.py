"""Suggesting which photos of a bulk upload show the same garment."""

import json
from io import BytesIO
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem
from app.services.ai_service import AIService, AIUnusableResponseError
from app.services.image_service import ImageService
from app.services.photo_grouping import MAX_GROUPING_PHOTOS, MAX_PHOTOS_PER_ITEM, parse_groups


def _jpeg(color="navy", size=(60, 80)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format="JPEG")
    return buffer.getvalue()


def _reply(groups) -> str:
    return json.dumps({"photos": [{"photo": 1, "garment": "tee"}], "groups": groups})


class TestParseGroups:
    def test_numbers_become_positions_with_the_main_photo_first(self):
        assert parse_groups(_reply([[2, 1, 3], [4]]), 4) == [[1, 0, 2], [3]]

    def test_groups_come_back_in_upload_order(self):
        assert parse_groups(_reply([[4, 3], [1, 2]]), 4) == [[0, 1], [3, 2]]

    def test_a_photo_the_model_left_out_stands_alone(self):
        assert parse_groups(_reply([[1, 3]]), 4) == [[0, 2], [1], [3]]

    @pytest.mark.parametrize(
        ("groups", "expected"),
        [
            ([[1, 2], [2, 3]], [[0, 1], [2]]),
            ([[1, 1, 2]], [[0, 1], [2]]),
            ([[0, 1, 9, -1, 2.5, True, None], [2]], [[0], [1], [2]]),
            ([["1", "2"], [3]], [[0, 1], [2]]),
            ([1, [2, 3]], [[0], [1, 2]]),
        ],
        ids=[
            "photo-in-two-groups",
            "repeated",
            "not-a-photo-number",
            "text-numbers",
            "bare-number",
        ],
    )
    def test_every_photo_lands_in_exactly_one_group(self, groups, expected):
        assert parse_groups(_reply(groups), 3) == expected

    def test_photos_past_the_per_item_limit_stand_alone(self):
        groups = parse_groups(_reply([[1, 2, 3, 4, 5, 6, 7]]), 7)

        assert groups == [[0, 1, 2, 3, 4], [5], [6]]
        assert len(groups[0]) == MAX_PHOTOS_PER_ITEM

    def test_reads_an_answer_wrapped_in_prose_and_a_code_fence(self):
        assert parse_groups(f"Sure!\n```json\n{_reply([[1, 2]])}\n```", 2) == [[0, 1]]

    @pytest.mark.parametrize(
        "text",
        ["", "I cannot tell.", "{}", '{"groups": []}', '{"groups": "1,2"}', '{"groups": [[7]]}'],
    )
    def test_an_answer_without_usable_groups_is_none(self, text):
        assert parse_groups(text, 2) is None


class TestGroupPhotos:
    async def _group(self, photos, content, error=None):
        service = AIService()
        call = AsyncMock(return_value=(content, error, None))
        with patch.object(service, "_call_with_fallback", call):
            return await service.group_photos(photos), call

    @pytest.mark.asyncio
    async def test_numbers_every_photo_for_the_model(self):
        groups, call = await self._group(
            [_jpeg("navy"), _jpeg("red"), _jpeg()], _reply([[1, 3], [2]])
        )

        assert groups == [[0, 2], [1]]
        parts = call.call_args.args[0][1]["content"]
        assert [p.get("text", "photo") for p in parts] == [
            "Photo 1:", "photo", "Photo 2:", "photo", "Photo 3:", "photo",
        ]  # fmt: skip

    @pytest.mark.asyncio
    async def test_an_unreadable_photo_stands_alone_and_is_not_sent(self):
        groups, call = await self._group(
            [_jpeg(), None, b"not an image", _jpeg()], _reply([[1, 2]])
        )

        assert groups == [[0, 3], [1], [2]]
        images = [p for p in call.call_args.args[0][1]["content"] if p["type"] == "image_url"]
        assert len(images) == 2

    @pytest.mark.asyncio
    async def test_a_single_readable_photo_needs_no_model(self):
        groups, call = await self._group([_jpeg(), None], "unused")

        assert groups == [[0], [1]]
        call.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unreadable_answer_raises(self):
        with pytest.raises(AIUnusableResponseError):
            await self._group([_jpeg(), _jpeg()], "no idea")

    @pytest.mark.asyncio
    async def test_an_unreachable_model_raises_its_error(self):
        with pytest.raises(TimeoutError):
            await self._group([_jpeg(), _jpeg()], None, TimeoutError("down"))


class TestSuggestGroupsEndpoint:
    URL = "/api/v1/items/suggest-groups"

    @staticmethod
    def _files(count):
        return [("images", (f"{i}.jpg", _jpeg(), "image/jpeg")) for i in range(count)]

    @pytest.mark.asyncio
    async def test_returns_groups_and_stores_nothing(
        self, client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
    ):
        with patch.object(AIService, "group_photos", AsyncMock(return_value=[[1, 0], [2]])):
            response = await client.post(self.URL, files=self._files(3), headers=auth_headers)

        assert response.status_code == 200
        assert response.json() == {"groups": [[1, 0], [2]]}
        items = select(func.count()).select_from(ClothingItem)
        assert await db_session.scalar(items.where(ClothingItem.user_id == test_user.id)) == 0

    @pytest.mark.asyncio
    async def test_a_file_that_is_not_a_photo_is_passed_as_unreadable(
        self, client: AsyncClient, auth_headers
    ):
        files = [*self._files(2), ("images", ("notes.txt", b"hello", "text/plain"))]
        with patch.object(
            AIService, "group_photos", AsyncMock(return_value=[[0], [1], [2]])
        ) as group:
            response = await client.post(self.URL, files=files, headers=auth_headers)

        assert response.status_code == 200
        photos = group.call_args.args[0]
        assert [photo is None for photo in photos] == [False, False, True]

    @pytest.mark.asyncio
    async def test_a_photo_that_breaks_the_decoder_is_passed_as_unreadable(
        self, client: AsyncClient, auth_headers
    ):
        with (
            patch.object(ImageService, "small_copy", side_effect=[b"a", SyntaxError("broken PNG")]),
            patch.object(AIService, "group_photos", AsyncMock(return_value=[[0], [1]])) as group,
        ):
            response = await client.post(self.URL, files=self._files(2), headers=auth_headers)

        assert response.status_code == 200
        assert group.call_args.args[0] == [b"a", None]

    @pytest.mark.asyncio
    async def test_no_database_connection_is_held_while_the_model_thinks(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession
    ):
        async def group_photos(_self, _photos):
            assert not db_session.in_transaction()
            return [[0], [1]]

        with patch.object(AIService, "group_photos", group_photos):
            response = await client.post(self.URL, files=self._files(2), headers=auth_headers)

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_too_many_photos_is_refused_with_the_limit(
        self, client: AsyncClient, auth_headers
    ):
        response = await client.post(
            self.URL, files=self._files(MAX_GROUPING_PHOTOS + 1), headers=auth_headers
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "BULK_LIMIT_EXCEEDED"
        assert response.json()["params"] == {"limit": MAX_GROUPING_PHOTOS}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error", "code"),
        [
            (AIUnusableResponseError("no groups"), "AI_RESPONSE_UNUSABLE"),
            (TimeoutError("down"), "AI_UNREACHABLE"),
        ],
    )
    async def test_a_failed_model_is_a_coded_502(
        self, client: AsyncClient, auth_headers, error, code
    ):
        with patch.object(AIService, "group_photos", AsyncMock(side_effect=error)):
            response = await client.post(self.URL, files=self._files(2), headers=auth_headers)

        assert response.status_code == 502
        assert response.json()["error_code"] == code

    @pytest.mark.asyncio
    async def test_vision_turned_off_is_a_coded_503(self, client: AsyncClient, auth_headers):
        from app.services.ai_service import AIDisabledError

        with patch("app.api.photo_groups.require_internal_ai", side_effect=AIDisabledError("off")):
            response = await client.post(self.URL, files=self._files(2), headers=auth_headers)

        assert response.status_code == 503
        assert response.json()["error_code"] == "AI_VISION_DISABLED"

    @pytest.mark.asyncio
    async def test_needs_a_signed_in_user(self, client: AsyncClient):
        response = await client.post(self.URL, files=self._files(2))

        assert response.status_code in (401, 403)
