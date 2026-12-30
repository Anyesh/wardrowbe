import base64
import io
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from PIL import Image

from app.services.ai_service import (
    MULTI_VIEW_PROMPT,
    AIResponseTruncatedError,
    AIService,
    AIUnusableResponseError,
    ClothingTags,
)
from app.utils.errors import Coded
from app.utils.locale import LANGUAGE_NAMES, SUPPORTED_LOCALES

FAKE_REQUEST = httpx.Request("POST", "http://ai-endpoint.test/chat/completions")


def _mock_response(json_data: dict, status_code: int = 200) -> httpx.Response:
    return httpx.Response(status_code, json=json_data, request=FAKE_REQUEST)


async def _complete(service: AIService, path: str) -> str:
    if path == "text":
        return await service.generate_text("suggest an outfit")
    content, error, _ = await service._call_with_fallback(
        [{"role": "user", "content": "tag this"}], "tags"
    )
    if error is not None:
        raise error
    return content


class TestLocalizedDescription:
    @pytest.mark.parametrize(
        ("locale", "language"),
        [
            ("en", "English"),
            ("zh-CN", "Simplified Chinese"),
            ("zh-TW", "Traditional Chinese"),
            ("ko", "Korean"),
            ("ja", "Japanese"),
            ("fr", "French"),
            ("de", "German"),
            ("it", "Italian"),
            ("tr", "Turkish"),
            ("es", "Spanish"),
        ],
    )
    @pytest.mark.asyncio
    async def test_only_description_prompt_uses_locale(self, locale, language):
        service = AIService()
        call = AsyncMock(
            side_effect=[
                ('{"type": "shirt", "material": "cotton"}', None, None),
                ("A shirt", None, None),
            ]
        )
        with (
            patch.object(service, "_preprocess_image", return_value="image-data"),
            patch.object(service, "_call_with_fallback", call),
        ):
            tags = await service.analyze_image(lambda: b"unused", locale=locale)

        tagging_messages = call.call_args_list[0].args[0]
        description_messages = call.call_args_list[1].args[0]
        assert language in description_messages[0]["content"]
        assert "{language}" not in description_messages[0]["content"]
        assert language not in tagging_messages[0]["content"]
        assert tags.type == "shirt"
        assert tags.material == "cotton"
        assert tags.description == "A shirt"

    def test_every_supported_locale_has_a_description_language(self):
        assert set(LANGUAGE_NAMES) == set(SUPPORTED_LOCALES)

    @pytest.mark.asyncio
    async def test_unexpected_stored_locale_falls_back_to_english(self):
        service = AIService()
        call = AsyncMock(side_effect=[(None, None, None), ("A shirt", None, None)])
        with (
            patch.object(service, "_preprocess_image", return_value="image-data"),
            patch.object(service, "_call_with_fallback", call),
        ):
            await service.analyze_image(lambda: b"unused", locale="unexpected")

        assert "in English" in call.call_args_list[1].args[0][0]["content"]

    @pytest.mark.parametrize(
        ("reply", "expected"),
        [
            ('"A navy shirt"', "A navy shirt"),
            ("“Eine blaue Bluse”", "Eine blaue Bluse"),
            ("「紺色のシャツ」", "紺色のシャツ"),
            ("『藍色襯衫』", "藍色襯衫"),
            ("« Chemise bleue »", "Chemise bleue"),
            ('Un "trench" beige', 'Un "trench" beige'),
            ('"Levi\'s" jeans in "indigo"', '"Levi\'s" jeans in "indigo"'),
            ("「ユニクロ」のシャツ、色は「紺」", "「ユニクロ」のシャツ、色は「紺」"),
        ],
        ids=[
            "ascii",
            "curly",
            "kagikakko",
            "double-kagikakko",
            "guillemets",
            "inner-quotes",
            "two-quoted-spans",
            "two-kagikakko-spans",
        ],
    )
    @pytest.mark.asyncio
    async def test_description_loses_wrapping_quotes_of_any_script(self, reply, expected):
        service = AIService()
        call = AsyncMock(side_effect=[(None, None, None), (reply, None, None)])
        with (
            patch.object(service, "_preprocess_image", return_value="image-data"),
            patch.object(service, "_call_with_fallback", call),
        ):
            tags = await service.analyze_image(lambda: b"unused", locale="en")

        assert tags.description == expected


def _sent_images(messages: list) -> list[str]:
    return [
        part["image_url"]["url"].removeprefix("data:image/jpeg;base64,")
        for part in messages[1]["content"]
        if part["type"] == "image_url"
    ]


def _photo_data(path, max_size=None) -> str:
    return f"data-{path.decode()}"


class TestMultiViewAnalysis:
    """A flat front photo hides the back, the fabric and the care label, so the extra photos
    of an item go to the model with the main one."""

    async def _analyze(self, extra_photo_names, preprocess=_photo_data) -> AsyncMock:
        service = AIService()
        call = AsyncMock(side_effect=[('{"type": "shirt"}', None, None), ("A shirt", None, None)])
        with (
            patch.object(service, "_preprocess_image", side_effect=preprocess),
            patch.object(service, "_call_with_fallback", call),
        ):
            await service.analyze_image(
                lambda: b"front.jpg",
                locale="en",
                extra_images=[name.encode for name in extra_photo_names],
            )
        return call

    @pytest.mark.asyncio
    async def test_each_photo_is_resized_before_reading_the_next(self):
        events = []

        def read(name):
            events.append(("read", name))
            return name.encode()

        def preprocess(data, max_size=None):
            events.append(("resize", data.decode()))
            return "encoded"

        service = AIService()
        with (
            patch.object(service, "_preprocess_image", side_effect=preprocess),
            patch.object(
                service, "_call_with_fallback", return_value=('{"type":"shirt"}', None, None)
            ),
        ):
            await service.analyze_image(
                lambda: read("front"),
                locale="en",
                extra_images=[lambda: read("back"), lambda: read("label")],
            )

        assert events == [
            ("read", "front"),
            ("resize", "front"),
            ("read", "back"),
            ("resize", "back"),
            ("read", "label"),
            ("resize", "label"),
        ]

    @pytest.mark.asyncio
    async def test_both_passes_see_every_photo_in_order(self):
        call = await self._analyze(["back.jpg", "label.jpg"])

        assert call.call_count == 2
        for sent in call.call_args_list:
            messages = sent.args[0]
            assert _sent_images(messages) == ["data-front.jpg", "data-back.jpg", "data-label.jpg"]
            assert MULTI_VIEW_PROMPT in messages[0]["content"]

    @pytest.mark.asyncio
    async def test_each_pass_carries_a_main_photo_only_fallback(self):
        call = await self._analyze(["back.jpg"])

        for sent in call.call_args_list:
            full, single = sent.args[0], sent.kwargs["single_image_messages"]
            assert _sent_images(single) == ["data-front.jpg"]
            assert MULTI_VIEW_PROMPT not in single[0]["content"]
            # Same instructions as the full request, minus the note about several photos.
            assert full[0]["content"].startswith(single[0]["content"])

    @pytest.mark.asyncio
    async def test_a_single_photo_is_sent_as_before(self):
        call = await self._analyze([])

        for sent in call.call_args_list:
            messages = sent.args[0]
            assert _sent_images(messages) == ["data-front.jpg"]
            assert MULTI_VIEW_PROMPT not in messages[0]["content"]
            assert sent.kwargs.get("single_image_messages") is None

    @pytest.mark.asyncio
    async def test_an_unreadable_extra_photo_is_left_out(self):
        def preprocess(path, max_size=None):
            if path.decode() == "broken.jpg":
                raise OSError("cannot identify image file")
            return _photo_data(path)

        call = await self._analyze(["broken.jpg", "label.jpg"], preprocess)

        for sent in call.call_args_list:
            assert _sent_images(sent.args[0]) == ["data-front.jpg", "data-label.jpg"]

    @pytest.mark.asyncio
    async def test_only_unreadable_extras_means_a_single_photo_request(self):
        def preprocess(path, max_size=None):
            if path.decode() == "broken.jpg":
                raise OSError("cannot identify image file")
            return _photo_data(path)

        call = await self._analyze(["broken.jpg"], preprocess)

        for sent in call.call_args_list:
            assert _sent_images(sent.args[0]) == ["data-front.jpg"]
            assert MULTI_VIEW_PROMPT not in sent.args[0][0]["content"]
            assert sent.kwargs.get("single_image_messages") is None

    @pytest.mark.asyncio
    async def test_extra_photos_keep_enough_detail_to_read_a_care_label(self, tmp_path):
        """At the main photo's 512px the small print of a care label is a blur, and the model
        guessed the lining's fibre for the garment's."""
        for name in ("front.jpg", "label.jpg"):
            Image.new("RGB", (1800, 2400), "white").save(tmp_path / name)
        service = AIService()
        call = AsyncMock(side_effect=[('{"type": "pants"}', None, None), ("Pants", None, None)])

        with patch.object(service, "_call_with_fallback", call):
            await service.analyze_image(
                (tmp_path / "front.jpg").read_bytes,
                locale="en",
                extra_images=[(tmp_path / "label.jpg").read_bytes],
            )

        for sent in call.call_args_list:
            sizes = [
                Image.open(io.BytesIO(base64.b64decode(data))).size
                for data in _sent_images(sent.args[0])
            ]
            assert sizes == [(384, 512), (1536, 2048)]

    def test_the_note_takes_the_material_from_the_main_fabric_not_the_lining(self):
        assert "main (outer, shell) fabric" in MULTI_VIEW_PROMPT
        assert "never the lining" in MULTI_VIEW_PROMPT

    @pytest.mark.asyncio
    async def test_an_unreadable_main_photo_still_fails(self):
        def preprocess(path, max_size=None):
            if path.decode() == "front.jpg":
                raise OSError("cannot identify image file")
            return _photo_data(path)

        with pytest.raises(OSError, match="cannot identify"):
            await self._analyze(["back.jpg"], preprocess)


class TestMultipleImagesRejection:
    """Some vision models take one image per request (Ollama's llama3.2-vision, many vLLM
    deployments). Those endpoints get the main photo alone instead of failing the item."""

    _ALL_PHOTOS = [{"role": "user", "content": "three photos"}]
    _MAIN_PHOTO = [{"role": "user", "content": "one photo"}]

    @staticmethod
    def _success_response() -> httpx.Response:
        return _mock_response({"model": "m", "choices": [{"message": {"content": "ok"}}]})

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status_code", "message"),
        [
            (500, "vision model only supports a single image per message"),
            (400, "At most 1 image(s) may be provided in one request."),
            (400, "Too many images provided. This model supports up to 1 images"),
            (400, "This model does not support multiple images"),
            (400, "Only 1 image allowed per request"),
            (400, "Maximum of 1 image per prompt"),
            (400, "limit of 1 image per message exceeded"),
            (200, "this model only supports one image"),
        ],
        ids=[
            "ollama",
            "vllm",
            "too-many",
            "multiple",
            "only-1",
            "maximum-of-1",
            "limit-of-1",
            "200-error-envelope",
        ],
    )
    async def test_retries_the_same_endpoint_with_the_main_photo_only(self, status_code, message):
        service = AIService()
        # One attempt: the switch to one photo must not spend it.
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        responses = [
            _mock_response({"error": {"message": message}}, status_code=status_code),
            self._success_response(),
        ]

        with patch("httpx.AsyncClient.post", side_effect=responses) as mock_post:
            content, err, _ = await service._call_with_fallback(
                self._ALL_PHOTOS, "tags", single_image_messages=self._MAIN_PHOTO
            )

        assert err is None
        assert content == "ok"
        assert mock_post.call_count == 2
        assert mock_post.call_args_list[0].kwargs["json"]["messages"] == self._ALL_PHOTOS
        assert mock_post.call_args_list[1].kwargs["json"]["messages"] == self._MAIN_PHOTO

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "message", ["Invalid API key", "image too large", "invalid image format"]
    )
    async def test_other_errors_keep_every_photo(self, message):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 3})
        responses = [
            _mock_response({"error": {"message": message}}, status_code=400),
            self._success_response(),
        ]

        with (
            patch("httpx.AsyncClient.post", side_effect=responses) as mock_post,
            patch("app.services.ai_service.asyncio.sleep"),
        ):
            content, err, _ = await service._call_with_fallback(
                self._ALL_PHOTOS, "tags", single_image_messages=self._MAIN_PHOTO
            )

        assert content == "ok"
        for sent in mock_post.call_args_list:
            assert sent.kwargs["json"]["messages"] == self._ALL_PHOTOS

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failure",
        [
            _mock_response(
                {"error": {"message": "input length exceeds the context length"}}, status_code=400
            ),
            httpx.ReadTimeout("timed out"),
        ],
        ids=["context-overflow", "timeout"],
    )
    async def test_the_last_attempt_sends_the_main_photo_only(self, failure):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 3})

        with (
            patch(
                "httpx.AsyncClient.post", side_effect=[failure, failure, self._success_response()]
            ) as mock_post,
            patch("app.services.ai_service.asyncio.sleep"),
        ):
            content, err, _ = await service._call_with_fallback(
                self._ALL_PHOTOS, "tags", single_image_messages=self._MAIN_PHOTO
            )

        assert err is None
        assert content == "ok"
        sent = [call.kwargs["json"]["messages"] for call in mock_post.call_args_list]
        assert sent == [self._ALL_PHOTOS, self._ALL_PHOTOS, self._MAIN_PHOTO]

    @pytest.mark.asyncio
    async def test_an_answer_cut_off_by_the_photos_is_retried_with_the_main_photo_only(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        cut_off = _mock_response(
            {"model": "m", "choices": [{"message": {"content": ""}, "finish_reason": "length"}]}
        )

        with patch(
            "httpx.AsyncClient.post", side_effect=[cut_off, self._success_response()]
        ) as mock_post:
            content, err, _ = await service._call_with_fallback(
                self._ALL_PHOTOS, "tags", single_image_messages=self._MAIN_PHOTO
            )

        assert err is None
        assert content == "ok"
        sent = [call.kwargs["json"]["messages"] for call in mock_post.call_args_list]
        assert sent == [self._ALL_PHOTOS, self._MAIN_PHOTO]

    @pytest.mark.asyncio
    async def test_without_a_fallback_the_rejection_is_an_ordinary_error(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        rejection = _mock_response(
            {"error": {"message": "vision model only supports a single image per message"}},
            status_code=500,
        )

        with patch("httpx.AsyncClient.post", side_effect=[rejection]) as mock_post:
            content, err, _ = await service._call_with_fallback(self._ALL_PHOTOS, "tags")

        assert content is None
        assert isinstance(err, httpx.HTTPStatusError)
        assert mock_post.call_count == 1

    @pytest.mark.asyncio
    async def test_the_main_photo_fallback_and_the_logprobs_fallback_combine(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        responses = [
            _mock_response(
                {"error": {"message": "vision model only supports a single image per message"}},
                status_code=500,
            ),
            _mock_response(
                {"error": {"message": 'Unknown name "logprobs": Cannot find field.'}},
                status_code=400,
            ),
            self._success_response(),
        ]

        with patch("httpx.AsyncClient.post", side_effect=responses) as mock_post:
            content, err, _ = await service._call_with_fallback(
                self._ALL_PHOTOS,
                "tags",
                request_logprobs=True,
                single_image_messages=self._MAIN_PHOTO,
            )

        assert content == "ok"
        last_body = mock_post.call_args_list[-1].kwargs["json"]
        assert last_body["messages"] == self._MAIN_PHOTO
        assert "logprobs" not in last_body

    @pytest.mark.asyncio
    async def test_the_description_pass_remembers_an_endpoint_takes_one_photo(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        responses = [
            _mock_response(
                {"error": {"message": "vision model only supports a single image per message"}},
                status_code=500,
            ),
            _mock_response(
                {"model": "m", "choices": [{"message": {"content": '{"type": "shirt"}'}}]}
            ),
            _mock_response({"model": "m", "choices": [{"message": {"content": "A navy shirt"}}]}),
        ]

        with (
            patch("httpx.AsyncClient.post", side_effect=responses) as mock_post,
            patch.object(service, "_preprocess_image", side_effect=_photo_data),
        ):
            tags = await service.analyze_image(
                lambda: b"front.jpg", locale="en", extra_images=[lambda: b"back.jpg"]
            )

        assert tags.description == "A navy shirt"
        sent = [_sent_images(call.kwargs["json"]["messages"]) for call in mock_post.call_args_list]
        assert sent == [
            ["data-front.jpg", "data-back.jpg"],
            ["data-front.jpg"],
            ["data-front.jpg"],
        ]

    @pytest.mark.asyncio
    async def test_the_next_endpoint_gets_every_photo_again(self):
        service = AIService(endpoints=[{"url": "http://single-image.test", "name": "local"}])
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        responses = [
            _mock_response(
                {"error": {"message": "vision model only supports a single image per message"}},
                status_code=500,
            ),
            _mock_response({"error": {"message": "upstream down"}}, status_code=503),
            self._success_response(),
        ]

        with patch("httpx.AsyncClient.post", side_effect=responses) as mock_post:
            content, err, _ = await service._call_with_fallback(
                self._ALL_PHOTOS, "tags", single_image_messages=self._MAIN_PHOTO
            )

        assert content == "ok"
        sent = [call.kwargs["json"]["messages"] for call in mock_post.call_args_list]
        assert sent == [self._ALL_PHOTOS, self._MAIN_PHOTO, self._ALL_PHOTOS]


class TestTagParsing:
    """Tests for AI response parsing."""

    def test_parse_valid_json(self):
        """Test parsing valid JSON response."""
        service = AIService()
        response = """
        {
            "type": "shirt",
            "primary_color": "blue",
            "colors": ["blue", "white"],
            "pattern": "striped",
            "material": "cotton",
            "formality": "casual",
            "confidence": 0.85
        }
        """
        tags = service._parse_tags_from_response(response)
        assert tags.type == "shirt"
        assert tags.primary_color == "blue"
        assert tags.colors == ["blue", "white"]
        assert tags.pattern == "striped"
        assert tags.material == "cotton"
        # Confidence is now computed by compute_tag_completeness (not AI self-reported)
        # type(0.25) + primary_color(0.20) + pattern(0.15) + formality(0.15) + material(0.10) + colors(0.05) = 0.90
        assert tags.confidence == 0.9

    def test_parse_json_in_markdown(self):
        """Test parsing JSON wrapped in markdown code block."""
        service = AIService()
        response = """
        Here's the analysis:
        ```json
        {
            "type": "pants",
            "primary_color": "black",
            "colors": ["black"],
            "material": "denim",
            "confidence": 0.9
        }
        ```
        """
        tags = service._parse_tags_from_response(response)
        assert tags.type == "pants"
        assert tags.primary_color == "black"
        assert tags.material == "denim"

    def test_parse_invalid_type(self):
        """Test that invalid type returns unknown."""
        service = AIService()
        response = """
        {
            "type": "invalid_type_xyz",
            "primary_color": "blue"
        }
        """
        tags = service._parse_tags_from_response(response)
        assert tags.type == "unknown"

    def test_rejected_type_is_kept_as_unrecognized(self):
        service = AIService()
        tags = service._parse_tags_from_response('{"type": " Culottes ", "primary_color": "black"}')
        assert tags.type == "unknown"
        assert tags.unrecognized_type == "culottes"

    def test_tights_are_recognized(self):
        service = AIService()
        tags = service._parse_tags_from_response('{"type": " Tights ", "primary_color": "black"}')
        assert tags.type == "tights"
        assert tags.unrecognized_type is None

    def test_missing_type_is_not_unrecognized(self):
        service = AIService()
        tags = service._parse_tags_from_response('{"primary_color": "black"}')
        assert tags.type == "unknown"
        assert tags.unrecognized_type is None

    def test_valid_type_is_not_unrecognized(self):
        service = AIService()
        tags = service._parse_tags_from_response('{"type": "socks"}')
        assert tags.unrecognized_type is None

    def test_parse_invalid_color(self):
        """Test that invalid colors are filtered out."""
        service = AIService()
        response = """
        {
            "type": "shirt",
            "primary_color": "chartreuse",
            "colors": ["blue", "invalid_color", "black"]
        }
        """
        tags = service._parse_tags_from_response(response)
        # Invalid colors should be removed
        assert tags.primary_color is None
        assert "blue" in tags.colors
        assert "black" in tags.colors
        assert "invalid_color" not in tags.colors

    def test_parse_grey_to_gray(self):
        """Test that 'grey' is normalized to 'gray'."""
        service = AIService()
        response = """
        {
            "type": "shirt",
            "primary_color": "grey"
        }
        """
        tags = service._parse_tags_from_response(response)
        assert tags.primary_color == "gray"

    def test_frontend_only_names_normalise_to_stored_colors(self):
        service = AIService()
        tags = service._parse_tags_from_response(
            '{"type": "pants", "primary_color": "Charcoal", '
            '"colors": ["charcoal", "gray", "khaki", "teal", "army green", "light-blue"]}'
        )
        assert tags.primary_color == "gray"
        assert tags.colors == ["gray", "tan", "blue", "olive", "light-blue"]

    def test_gold_and_silver_are_stored_not_aliased(self):
        service = AIService()
        tags = service._parse_tags_from_response(
            '{"type": "belt", "primary_color": "gold", "colors": ["gold", "silver"]}'
        )
        assert tags.primary_color == "gold"
        assert tags.colors == ["gold", "silver"]

    def test_parse_invalid_json(self):
        """Test parsing completely invalid response."""
        service = AIService()
        response = "This is not JSON at all, just some random text."
        tags = service._parse_tags_from_response(response)
        assert tags.type == "unknown"
        assert tags.raw_response == response

    def test_parse_confidence_computed_from_completeness(self):
        """Test that confidence is computed from tag completeness, not AI self-reported value."""
        service = AIService()
        response = """
        {
            "type": "shirt",
            "confidence": 1.5
        }
        """
        tags = service._parse_tags_from_response(response)
        # Confidence is now computed by compute_tag_completeness: type only = 0.25
        assert tags.confidence == 0.25

    def test_parse_valid_formality(self):
        """Test parsing formality levels."""
        service = AIService()
        response = """
        {
            "type": "blazer",
            "formality": "business-casual"
        }
        """
        tags = service._parse_tags_from_response(response)
        assert tags.formality == "business-casual"

    def test_parse_invalid_formality(self):
        """Test that invalid formality is None."""
        service = AIService()
        response = """
        {
            "type": "shirt",
            "formality": "ultra-super-formal"
        }
        """
        tags = service._parse_tags_from_response(response)
        assert tags.formality is None

    def test_parse_very_formal(self):
        service = AIService()
        response = '{"type": "suit", "formality": "very-formal", "material": "shearling"}'
        tags = service._parse_tags_from_response(response)
        assert tags.type == "suit"
        assert tags.formality == "very-formal"
        assert tags.material == "shearling"

    def test_parse_down_material(self):
        service = AIService()
        tags = service._parse_tags_from_response('{"type": "jacket", "material": "down"}')
        assert tags.material == "down"


class TestClothingTags:
    """Tests for ClothingTags model."""

    def test_default_values(self):
        """Test default values for ClothingTags."""
        tags = ClothingTags()
        assert tags.type == "unknown"
        assert tags.colors == []
        assert tags.style == []
        assert tags.confidence == 0.0

    def test_full_construction(self):
        """Test constructing ClothingTags with all fields."""
        tags = ClothingTags(
            type="jacket",
            subtype="blazer",
            primary_color="navy",
            colors=["navy", "white"],
            pattern="solid",
            material="wool",
            style=["formal", "classic"],
            formality="formal",
            season=["fall", "winter"],
            confidence=0.92,
            description="A classic navy blazer",
        )
        assert tags.type == "jacket"
        assert tags.subtype == "blazer"
        assert tags.primary_color == "navy"
        assert len(tags.colors) == 2
        assert tags.confidence == 0.92


class TestGenerateTextTruncatedResponse:
    """Regression tests for issue #139: reasoning-capable models (e.g. Qwen3 via

    LM Studio) can exhaust the entire completion token budget on their
    ``reasoning_content`` chain-of-thought, leaving ``message.content`` empty with
    ``finish_reason == "length"``. That used to surface as an opaque "Could not parse
    AI response as JSON: " error, further masked upstream as a generic "AI service is
    not available" message. It should now raise AIResponseTruncatedError with the real
    cause, every retry attempt, so callers can tell the user what actually happened.
    """

    @staticmethod
    def _truncated_reasoning_response() -> dict:
        # Mirrors the exact shape reported in the issue's attached LM Studio /
        # backend logs: assistant content is empty, the model's chain-of-thought
        # landed in reasoning_content instead, and finish_reason is "length".
        return {
            "id": "chatcmpl-j0ue2a2xp0kziw0f8gof",
            "object": "chat.completion",
            "model": "qwen/qwen3.5-9b",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "reasoning_content": "The user wants me to create 3 outfits...",
                        "tool_calls": [],
                    },
                    "finish_reason": "length",
                }
            ],
            "usage": {"prompt_tokens": 3417, "completion_tokens": 4775, "total_tokens": 8192},
        }

    @pytest.mark.asyncio
    async def test_empty_content_with_reasoning_raises_truncated_error(self):
        service = AIService()
        mock_response = _mock_response(self._truncated_reasoning_response())

        with patch("httpx.AsyncClient.post", return_value=mock_response):
            with pytest.raises(AIResponseTruncatedError) as exc_info:
                await service.generate_text("suggest an outfit")

        message = str(exc_info.value)
        assert "reasoning" in message
        assert "AI_MAX_TOKENS" in message

    @pytest.mark.asyncio
    async def test_empty_content_without_reasoning_still_raises_truncated_error(self):
        service = AIService()
        payload = self._truncated_reasoning_response()
        del payload["choices"][0]["message"]["reasoning_content"]
        mock_response = _mock_response(payload)

        with patch("httpx.AsyncClient.post", return_value=mock_response):
            with pytest.raises(AIResponseTruncatedError):
                await service.generate_text("suggest an outfit")

    @pytest.mark.asyncio
    async def test_missing_content_key_raises_truncated_error(self):
        # Some providers omit the "content" key entirely instead of returning ""
        # when the response is truncated; bracket access would raise KeyError
        # instead of the actionable AIResponseTruncatedError.
        service = AIService()
        payload = self._truncated_reasoning_response()
        del payload["choices"][0]["message"]["content"]
        mock_response = _mock_response(payload)

        with patch("httpx.AsyncClient.post", return_value=mock_response):
            with pytest.raises(AIResponseTruncatedError):
                await service.generate_text("suggest an outfit")

    @pytest.mark.asyncio
    async def test_normal_response_is_unaffected(self):
        service = AIService()
        payload = self._truncated_reasoning_response()
        payload["choices"][0]["message"]["content"] = '{"outfits": []}'
        payload["choices"][0]["message"]["reasoning_content"] = ""
        payload["choices"][0]["finish_reason"] = "stop"
        mock_response = _mock_response(payload)

        with patch("httpx.AsyncClient.post", return_value=mock_response):
            content = await service.generate_text("suggest an outfit")

        assert content == '{"outfits": []}'


class TestGenerateTextErrorEnvelope:
    """HTTP 200 provider error envelopes must use normal retry/fallback handling."""

    @staticmethod
    def _success_response() -> httpx.Response:
        return _mock_response(
            {
                "model": "text-model",
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            }
        )

    @pytest.mark.asyncio
    async def test_generate_text_retries_after_200_error_envelope(self):
        service = AIService()
        error_envelope = _mock_response({"error": {"message": "The operation was aborted"}})

        with patch(
            "httpx.AsyncClient.post", side_effect=[error_envelope, self._success_response()]
        ) as mock_post:
            content = await service.generate_text("suggest an outfit")

        assert content == "ok"
        assert mock_post.call_count == 2

    @pytest.mark.asyncio
    async def test_generate_text_repeated_200_error_envelope_raises_controlled_error(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        error_envelope = _mock_response({"error": {"message": "The operation was aborted"}})

        with patch("httpx.AsyncClient.post", return_value=error_envelope):
            with pytest.raises(RuntimeError, match="The operation was aborted"):
                await service.generate_text("suggest an outfit")


class TestEmptyCompletion:
    """A blank vision completion read as success left analyze_image storing an "unknown"
    item with no error to raise, so both paths must treat it as a failed attempt."""

    @staticmethod
    def _empty_vision_response() -> dict:
        return {
            "model": "vision-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": ""},
                    "finish_reason": "length",
                }
            ],
        }

    @pytest.mark.asyncio
    async def test_blank_completion_is_not_treated_as_success(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        mock_response = _mock_response(self._empty_vision_response())

        with patch("httpx.AsyncClient.post", return_value=mock_response):
            content, error, _ = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags"
            )

        assert content is None
        assert isinstance(error, AIResponseTruncatedError)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("first_endpoint", "retryable"),
        [("unreachable", True), ("cut-off", False)],
    )
    async def test_cutoff_is_retryable_unless_every_endpoint_cut_off(
        self, first_endpoint, retryable
    ):
        service = AIService(endpoints=[{"url": "http://custom:11434/v1", "name": "custom"}])
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        first = (
            httpx.ConnectError("custom down")
            if first_endpoint == "unreachable"
            else _mock_response(self._empty_vision_response())
        )

        with patch(
            "httpx.AsyncClient.post",
            side_effect=[first, _mock_response(self._empty_vision_response())],
        ):
            _, error, _ = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags"
            )

        assert isinstance(error, AIResponseTruncatedError)
        assert error.retryable is retryable

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["vision", "text"])
    @pytest.mark.parametrize(("finish_reason", "expected_calls"), [("length", 1), ("stop", 3)])
    async def test_only_an_empty_completion_that_can_change_is_retried(
        self, path, finish_reason, expected_calls
    ):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 3})
        payload = self._empty_vision_response()
        payload["choices"][0]["finish_reason"] = finish_reason

        with (
            patch("httpx.AsyncClient.post", return_value=_mock_response(payload)) as mock_post,
            patch("app.services.ai_service.asyncio.sleep"),
        ):
            with pytest.raises(AIResponseTruncatedError) as exc_info:
                await _complete(service, path)

        assert mock_post.call_count == expected_calls
        assert exc_info.value.retryable is (finish_reason != "length")

    def _analyze_responses(self, tags_content: str, description: str | int) -> list:
        tags_payload = self._empty_vision_response()
        tags_payload["choices"][0]["message"]["content"] = tags_content
        if isinstance(description, int):
            return [
                _mock_response(tags_payload),
                _mock_response({"error": "upstream down"}, status_code=description),
            ]
        description_payload = self._empty_vision_response()
        description_payload["choices"][0]["message"]["content"] = description
        description_payload["choices"][0]["finish_reason"] = "stop" if description else "length"
        return [_mock_response(tags_payload), _mock_response(description_payload)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("max_retries", "tags_content", "description", "expected_error", "message", "retryable"),
        [
            (1, "", "", AIResponseTruncatedError, "empty response", False),
            (1, "", 503, AIResponseTruncatedError, "empty response", True),
            (
                1,
                "I cannot identify this garment.",
                500,
                AIUnusableResponseError,
                "no usable tags",
                True,
            ),
            (1, "{}", '""', AIUnusableResponseError, "empty description reply", True),
            (0, "", "", AIUnusableResponseError, "nothing usable", True),
        ],
        ids=[
            "empty-completions",
            "cut-tags-transient-description",
            "unparseable-tags",
            "empty-json-empty-description",
            "no-attempts",
        ],
    )
    async def test_analyze_image_raises_when_neither_pass_returns_anything_usable(
        self, max_retries, tags_content, description, expected_error, message, retryable
    ):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": max_retries})

        with (
            patch(
                "httpx.AsyncClient.post",
                side_effect=self._analyze_responses(tags_content, description),
            ),
            patch.object(AIService, "_preprocess_image", return_value="base64data"),
        ):
            with pytest.raises(expected_error, match=message) as exc_info:
                await service.analyze_image(lambda: b"unused", locale="en")

        assert type(exc_info.value) is expected_error
        assert getattr(exc_info.value, "retryable", True) is retryable

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tags_content", "description", "expected"),
        [
            ('{"type": "kimono"}', 500, {"unrecognized_type": "kimono"}),
            ('{"subtype": "maxi"}', 500, {"subtype": "maxi"}),
            ("", "A navy jumpsuit", {"description": "A navy jumpsuit"}),
        ],
        ids=["unsupported-type-only", "subtype-only", "description-only"],
    )
    async def test_analyze_image_keeps_a_partial_result(self, tags_content, description, expected):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})

        with (
            patch(
                "httpx.AsyncClient.post",
                side_effect=self._analyze_responses(tags_content, description),
            ),
            patch.object(AIService, "_preprocess_image", return_value="base64data"),
        ):
            tags = await service.analyze_image(lambda: b"unused", locale="en")

        assert tags.type == "unknown"
        for field, value in expected.items():
            assert getattr(tags, field) == value


class TestLogprobsRejection:
    """Regression tests for issue #143: providers like Gemini reject the

    logprobs/top_logprobs request params with a 400, which used to burn every
    retry attempt and leave tags empty (while the separate, logprobs-free
    description call succeeded silently, giving no indication of the failure).
    """

    _TAGS_CONTENT = '{"type": "shirt", "primary_color": "blue", "colors": ["blue"]}'

    @staticmethod
    def _logprobs_rejected_response() -> httpx.Response:
        # Mirrors Gemini's OpenAI-compat error shape from the issue report.
        return _mock_response(
            {"error": {"message": 'Unknown name "logprobs": Cannot find field.'}},
            status_code=400,
        )

    @staticmethod
    def _success_response(content: str) -> httpx.Response:
        return _mock_response(
            {
                "model": "gemini-2.0-flash",
                "choices": [{"message": {"content": content}}],
            }
        )

    @pytest.mark.asyncio
    async def test_retries_without_logprobs_after_rejection(self):
        service = AIService()
        responses = [self._logprobs_rejected_response(), self._success_response(self._TAGS_CONTENT)]

        with patch("httpx.AsyncClient.post", side_effect=responses) as mock_post:
            content, err, logprobs_content = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags", request_logprobs=True
            )

        assert err is None
        assert content == self._TAGS_CONTENT
        assert logprobs_content is None
        assert mock_post.call_count == 2
        first_body = mock_post.call_args_list[0].kwargs["json"]
        second_body = mock_post.call_args_list[1].kwargs["json"]
        assert first_body["logprobs"] is True
        assert "logprobs" not in second_body
        assert "top_logprobs" not in second_body

    @pytest.mark.asyncio
    async def test_retries_without_logprobs_after_200_error_envelope(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        error_envelope = _mock_response(
            {"error": {"message": 'Unknown name "logprobs": Cannot find field.'}}
        )
        responses = [error_envelope, self._success_response(self._TAGS_CONTENT)]

        with patch("httpx.AsyncClient.post", side_effect=responses) as mock_post:
            content, err, logprobs_content = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags", request_logprobs=True
            )

        assert err is None
        assert content == self._TAGS_CONTENT
        assert logprobs_content is None
        assert mock_post.call_count == 2
        first_body = mock_post.call_args_list[0].kwargs["json"]
        second_body = mock_post.call_args_list[1].kwargs["json"]
        assert first_body["logprobs"] is True
        assert "logprobs" not in second_body
        assert "top_logprobs" not in second_body

    @pytest.mark.asyncio
    async def test_repeated_200_error_envelope_returns_controlled_error(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        error_envelope = _mock_response({"error": {"message": "The operation was aborted"}})

        with patch("httpx.AsyncClient.post", return_value=error_envelope) as mock_post:
            content, err, logprobs_content = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags", request_logprobs=True
            )

        assert content is None
        assert isinstance(err, RuntimeError)
        assert "The operation was aborted" in str(err)
        assert logprobs_content is None
        assert mock_post.call_count == 1

    @pytest.mark.asyncio
    async def test_transient_200_error_envelope_keeps_logprobs_and_backs_off(self):
        # An overloaded provider says nothing about logprobs, so dropping them would cost
        # the item its logprobs confidence and hammer the endpoint with no backoff.
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 2})
        error_envelope = _mock_response({"error": {"message": "Model is overloaded"}})
        logprobs = [{"token": "shirt", "logprob": -0.1}]
        success = _mock_response(
            {
                "model": "gemini-2.0-flash",
                "choices": [
                    {"message": {"content": self._TAGS_CONTENT}, "logprobs": {"content": logprobs}}
                ],
            }
        )

        with (
            patch("httpx.AsyncClient.post", side_effect=[error_envelope, success]) as mock_post,
            patch("app.services.ai_service.asyncio.sleep") as mock_sleep,
        ):
            content, err, logprobs_content = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags", request_logprobs=True
            )

        assert err is None
        assert content == self._TAGS_CONTENT
        assert logprobs_content == logprobs
        assert mock_post.call_args_list[1].kwargs["json"]["logprobs"] is True
        mock_sleep.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_logprobs_rejection_does_not_consume_retry_budget(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        responses = [self._logprobs_rejected_response(), self._success_response(self._TAGS_CONTENT)]

        with patch("httpx.AsyncClient.post", side_effect=responses) as mock_post:
            content, err, _ = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags", request_logprobs=True
            )

        assert err is None
        assert content == self._TAGS_CONTENT
        assert mock_post.call_count == 2

    @pytest.mark.asyncio
    async def test_unrelated_400_is_not_treated_as_logprobs_rejection(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        unrelated_400 = _mock_response({"error": {"message": "invalid model"}}, status_code=400)

        with patch("httpx.AsyncClient.post", return_value=unrelated_400) as mock_post:
            content, err, _ = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags", request_logprobs=True
            )

        assert content is None
        assert err is not None
        assert mock_post.call_count == 1


class TestReasoningEffort:
    """Tests for reasoning_effort configuration, rejection handling, and recovery."""

    @staticmethod
    def _reasoning_effort_rejected_response() -> httpx.Response:
        return _mock_response(
            {
                "error": {
                    "message": "Unsupported parameter: 'reasoning_effort' is not supported with this model."
                }
            },
            status_code=400,
        )

    @staticmethod
    def _success_response(content: str = '{"outfits": []}') -> httpx.Response:
        return _mock_response(
            {
                "model": "gemma4:12b",
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            }
        )

    @pytest.mark.asyncio
    async def test_generate_text_includes_default_reasoning_effort(self):
        service = AIService()
        mock_response = self._success_response()

        with patch("httpx.AsyncClient.post", return_value=mock_response) as mock_post:
            await service.generate_text("suggest an outfit")

        assert mock_post.call_count == 1
        body = mock_post.call_args.kwargs["json"]
        assert body.get("reasoning_effort") == "none"

    @pytest.mark.asyncio
    async def test_generate_text_retries_without_reasoning_effort_after_rejection(self):
        service = AIService()
        responses = [self._reasoning_effort_rejected_response(), self._success_response()]

        with patch("httpx.AsyncClient.post", side_effect=responses) as mock_post:
            content = await service.generate_text("suggest an outfit")

        assert content == '{"outfits": []}'
        assert mock_post.call_count == 2
        first_body = mock_post.call_args_list[0].kwargs["json"]
        second_body = mock_post.call_args_list[1].kwargs["json"]
        assert first_body.get("reasoning_effort") == "none"
        assert "reasoning_effort" not in second_body

    @pytest.mark.asyncio
    async def test_generate_text_retries_without_reasoning_effort_after_200_error_envelope(self):
        service = AIService()
        rejected = _mock_response(
            {"error": {"message": "Unsupported parameter: 'reasoning_effort'"}}
        )
        with patch(
            "httpx.AsyncClient.post", side_effect=[rejected, self._success_response()]
        ) as mock_post:
            content = await service.generate_text("suggest an outfit")

        assert content == '{"outfits": []}'
        assert "reasoning_effort" not in mock_post.call_args_list[1].kwargs["json"]

    @pytest.mark.asyncio
    async def test_vision_retries_without_reasoning_effort_after_200_error_envelope(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        rejected = _mock_response(
            {"error": {"message": "Unsupported parameter: 'reasoning_effort'"}}
        )
        with patch(
            "httpx.AsyncClient.post", side_effect=[rejected, self._success_response("tags")]
        ) as mock_post:
            content, err, _ = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags"
            )

        assert err is None
        assert content == "tags"
        assert "reasoning_effort" not in mock_post.call_args_list[1].kwargs["json"]

    @pytest.mark.asyncio
    async def test_empty_content_with_ollama_reasoning_raises_truncated_error(self):
        service = AIService()
        # Ollama returns "reasoning", not "reasoning_content"
        ollama_response = _mock_response(
            {
                "id": "chatcmpl-123",
                "model": "gemma4:12b",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "reasoning": "Let me think about styling outfits...",
                        },
                        "finish_reason": "length",
                    }
                ],
            }
        )

        with patch("httpx.AsyncClient.post", return_value=ollama_response):
            with pytest.raises(AIResponseTruncatedError) as exc_info:
                await service.generate_text("suggest an outfit")

        assert "reasoning" in str(exc_info.value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["vision", "text"])
    async def test_truncation_recovers_by_retrying_with_none(self, path):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_reasoning_effort": "high"})
        truncated = _mock_response(
            {
                "id": "chatcmpl-123",
                "model": "gemma4:12b",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "reasoning": "Thinking consumed all tokens...",
                        },
                        "finish_reason": "length",
                    }
                ],
            }
        )
        success = self._success_response('{"outfits": [{"items": [1, 2]}]}')

        with patch("httpx.AsyncClient.post", side_effect=[truncated, success]) as mock_post:
            result = await _complete(service, path)

        assert "items" in result
        assert mock_post.call_count == 2
        # First call had reasoning_effort="high"
        assert mock_post.call_args_list[0].kwargs["json"].get("reasoning_effort") == "high"
        # Recovered call switched to reasoning_effort="none"
        assert mock_post.call_args_list[1].kwargs["json"].get("reasoning_effort") == "none"

    @pytest.mark.asyncio
    async def test_ollama_invalid_think_value_falls_back_without_reasoning_effort(self):
        # Ollama releases predating the "none" effort level reject it without ever naming
        # reasoning_effort, so matching only OpenAI's wording would fail every request.
        service = AIService()
        ollama_rejection = _mock_response(
            {
                "error": 'invalid think value: "none" (must be "high", "medium", "low", true, or false)'
            },
            status_code=400,
        )

        with patch(
            "httpx.AsyncClient.post", side_effect=[ollama_rejection, self._success_response()]
        ) as mock_post:
            content = await service.generate_text("suggest an outfit")

        assert content == '{"outfits": []}'
        assert mock_post.call_count == 2
        assert mock_post.call_args_list[0].kwargs["json"].get("reasoning_effort") == "none"
        assert "reasoning_effort" not in mock_post.call_args_list[1].kwargs["json"]

    @pytest.mark.asyncio
    async def test_transient_empty_response_still_retries(self):
        service = AIService()
        empty = _mock_response(
            {
                "model": "gemma3:latest",
                "choices": [{"message": {"content": ""}, "finish_reason": "stop"}],
            }
        )

        with patch(
            "httpx.AsyncClient.post", side_effect=[empty, self._success_response()]
        ) as mock_post:
            content = await service.generate_text("suggest an outfit")

        assert content == '{"outfits": []}'
        assert mock_post.call_count == 2

    @pytest.mark.asyncio
    async def test_length_cutoff_at_lowest_effort_does_not_retry(self):
        service = AIService()
        truncated = _mock_response(
            {
                "model": "gemma4:12b",
                "choices": [
                    {
                        "message": {"content": "", "reasoning": "still thinking"},
                        "finish_reason": "length",
                    }
                ],
            }
        )

        with patch("httpx.AsyncClient.post", return_value=truncated) as mock_post:
            with pytest.raises(AIResponseTruncatedError):
                await service.generate_text("suggest an outfit")

        assert mock_post.call_count == 1

    @pytest.mark.asyncio
    async def test_generate_text_lower_reasoning_respects_retry_limit(self):
        service = AIService()
        service.settings = service.settings.model_copy(
            update={"ai_max_retries": 1, "ai_reasoning_effort": "high"}
        )
        truncated = _mock_response(
            {
                "model": "gemma4:12b",
                "choices": [
                    {
                        "message": {"content": "", "reasoning": "still thinking"},
                        "finish_reason": "length",
                    }
                ],
            }
        )

        with patch("httpx.AsyncClient.post", return_value=truncated) as mock_post:
            with pytest.raises(AIResponseTruncatedError):
                await service.generate_text("suggest an outfit")

        assert mock_post.call_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["text", "vision"])
    @pytest.mark.parametrize("status_code", [400, 200])
    async def test_unrelated_unsupported_parameter_does_not_strip_reasoning_effort(
        self, path, status_code
    ):
        service = AIService()
        service.settings = service.settings.model_copy(
            update={"ai_max_retries": 1, "ai_reasoning_effort": "none"}
        )
        rejected = _mock_response(
            {
                "error": {
                    "message": "Unsupported parameter: 'seed' is not supported with this model.",
                    "type": "invalid_request_error",
                    "code": "unsupported_parameter",
                }
            },
            status_code=status_code,
        )
        expected_error = httpx.HTTPStatusError if status_code == 400 else RuntimeError

        with patch("httpx.AsyncClient.post", return_value=rejected) as mock_post:
            with pytest.raises(expected_error):
                await _complete(service, path)

        assert mock_post.call_count == 1
        assert mock_post.call_args.kwargs["json"]["reasoning_effort"] == "none"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["text", "vision"])
    @pytest.mark.parametrize(
        "message",
        [
            "Model grok-4-1-fast does not support parameter reasoningEffort.",
            "This model does not support reasoning.",
        ],
    )
    async def test_strips_reasoning_effort_whatever_the_provider_calls_it(self, path, message):
        service = AIService()
        service.settings = service.settings.model_copy(
            update={"ai_max_retries": 1, "ai_reasoning_effort": "none"}
        )
        rejected = _mock_response(
            {"code": "Client specified an invalid argument", "error": message}, status_code=400
        )

        with patch(
            "httpx.AsyncClient.post", side_effect=[rejected, self._success_response()]
        ) as mock_post:
            await _complete(service, path)

        assert mock_post.call_count == 2
        assert "reasoning_effort" not in mock_post.call_args.kwargs["json"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("include_param", [True, False])
    async def test_unrelated_param_mentioning_reasoning_model_does_not_strip_reasoning_effort(
        self, include_param
    ):
        service = AIService()
        service.settings = service.settings.model_copy(
            update={"ai_max_retries": 1, "ai_reasoning_effort": "none"}
        )
        error_payload = {
            "message": "Unsupported value: 'temperature' does not support 0.4 with this reasoning model.",
            "code": "unsupported_value",
        }
        if include_param:
            error_payload["param"] = "temperature"
        rejected = _mock_response({"error": error_payload}, status_code=400)

        with patch("httpx.AsyncClient.post", return_value=rejected) as mock_post:
            with pytest.raises(httpx.HTTPStatusError):
                await service.generate_text("suggest an outfit")

        assert mock_post.call_count == 1


class TestMaxTokensRejection:
    """Issue #369: newer OpenAI models only accept max_completion_tokens."""

    _MESSAGE = (
        "Unsupported parameter: 'max_tokens' is not supported with this model. "
        "Use 'max_completion_tokens' instead."
    )

    @classmethod
    def _rejected(cls, status_code: int = 400) -> httpx.Response:
        return _mock_response(
            {
                "error": {
                    "message": cls._MESSAGE,
                    "type": "invalid_request_error",
                    "param": "max_tokens",
                    "code": "unsupported_parameter",
                }
            },
            status_code=status_code,
        )

    @staticmethod
    def _success() -> httpx.Response:
        return _mock_response(
            {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["text", "vision"])
    @pytest.mark.parametrize("status_code", [400, 200])
    async def test_retries_with_max_completion_tokens(self, path, status_code):
        service = AIService()
        # A single attempt proves the parameter swap does not consume the retry budget.
        service.settings = service.settings.model_copy(
            update={"ai_max_retries": 1, "ai_reasoning_effort": "none"}
        )

        with patch(
            "httpx.AsyncClient.post", side_effect=[self._rejected(status_code), self._success()]
        ) as mock_post:
            assert await _complete(service, path) == "ok"

        first, second = (call.kwargs["json"] for call in mock_post.call_args_list)
        assert first["max_tokens"] == service.settings.ai_max_tokens
        assert "max_completion_tokens" not in first
        assert second["max_completion_tokens"] == service.settings.ai_max_tokens
        assert "max_tokens" not in second
        # Dropping it would also make the text path's temperature invalid on these models.
        assert second["reasoning_effort"] == "none"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["text", "vision"])
    async def test_recovers_when_reasoning_effort_is_rejected_too(self, path):
        service = AIService()
        service.settings = service.settings.model_copy(
            update={"ai_max_retries": 1, "ai_reasoning_effort": "none"}
        )
        effort_rejected = _mock_response(
            {"error": {"message": "Unsupported value: 'reasoning_effort' does not support 'none'"}},
            status_code=400,
        )

        with patch(
            "httpx.AsyncClient.post",
            side_effect=[self._rejected(), effort_rejected, self._success()],
        ) as mock_post:
            assert await _complete(service, path) == "ok"

        last = mock_post.call_args_list[-1].kwargs["json"]
        assert "max_completion_tokens" in last
        assert "max_tokens" not in last
        assert "reasoning_effort" not in last

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["text", "vision"])
    async def test_too_large_value_does_not_switch_parameter(self, path):
        service = AIService()
        too_large = _mock_response(
            {
                "error": {
                    "message": "max_tokens is too large: 200000. This model supports at most "
                    "16384 completion tokens, whereas you provided 200000.",
                    "param": "max_tokens",
                    "code": "invalid_value",
                }
            },
            status_code=400,
        )

        with (
            patch("httpx.AsyncClient.post", return_value=too_large) as mock_post,
            patch("app.services.ai_service.asyncio.sleep", new=AsyncMock()),
            pytest.raises(httpx.HTTPStatusError),
        ):
            await _complete(service, path)

        bodies = [call.kwargs["json"] for call in mock_post.call_args_list]
        assert len(bodies) == service.settings.ai_max_retries
        assert all("max_tokens" in body for body in bodies)
        assert all("max_completion_tokens" not in body for body in bodies)

    @pytest.mark.asyncio
    async def test_tagging_recovers_from_logprobs_403_then_max_tokens_400(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_reasoning_effort": "none"})
        logprobs_rejected = _mock_response(
            {
                "error": {
                    "message": "You are not allowed to request logprobs from this model",
                    "type": "invalid_request_error",
                    "param": None,
                    "code": None,
                }
            },
            status_code=403,
        )

        with patch(
            "httpx.AsyncClient.post",
            side_effect=[logprobs_rejected, self._rejected(), self._success()],
        ) as mock_post:
            content, error, _ = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags", request_logprobs=True
            )

        assert (content, error) == ("ok", None)
        last = mock_post.call_args_list[-1].kwargs["json"]
        assert "logprobs" not in last
        assert "max_completion_tokens" in last
        assert last["reasoning_effort"] == "none"

    @pytest.mark.asyncio
    async def test_unrelated_403_is_not_retried_without_logprobs(self):
        service = AIService()
        forbidden = _mock_response({"error": {"message": "Forbidden"}}, status_code=403)

        with (
            patch("httpx.AsyncClient.post", return_value=forbidden) as mock_post,
            patch("app.services.ai_service.asyncio.sleep", new=AsyncMock()),
        ):
            _, error, _ = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags", request_logprobs=True
            )

        assert isinstance(error, httpx.HTTPStatusError)
        assert all("logprobs" in call.kwargs["json"] for call in mock_post.call_args_list)


class TestCodedFailures:
    """Every failure the tagging worker stores must carry a code the UI can translate."""

    @staticmethod
    def _service() -> AIService:
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 1})
        return service

    def test_truncated_error_carries_its_token_budget_as_a_param(self):
        error = AIResponseTruncatedError("cut off", retryable=False, max_tokens=4096)

        assert isinstance(error, Coded)
        assert isinstance(error, RuntimeError)
        assert error.code == "AI_RESPONSE_EMPTY"
        assert error.params == {"max_tokens": 4096}
        assert error.max_tokens == 4096
        assert error.retryable is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["vision", "text"])
    async def test_provider_error_envelope_is_coded(self, path):
        envelope = _mock_response({"error": {"message": "model qwen2.5vl not found"}})

        with patch("httpx.AsyncClient.post", return_value=envelope):
            with pytest.raises(RuntimeError, match="model qwen2.5vl not found") as exc_info:
                await _complete(self._service(), path)

        assert isinstance(exc_info.value, Coded)
        assert exc_info.value.code == "AI_PROVIDER_ERROR"
        assert exc_info.value.params == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["vision", "text"])
    @pytest.mark.parametrize(
        ("body", "cause"),
        [
            (b"<html>Bad Gateway</html>", ValueError),
            (b'{"object": "chat.completion"}', KeyError),
            (b'{"choices": []}', IndexError),
            (b"[1, 2]", TypeError),
            (b'{"choices": [{"finish_reason": "stop"}]}', None),
        ],
        ids=["not-json", "no-choices", "empty-choices", "not-an-object", "no-message"],
    )
    async def test_unreadable_200_body_is_coded_and_keeps_its_cause(self, path, body, cause):
        response = httpx.Response(200, content=body, request=FAKE_REQUEST)

        with patch("httpx.AsyncClient.post", return_value=response):
            with pytest.raises(AIUnusableResponseError) as exc_info:
                await _complete(self._service(), path)

        assert exc_info.value.code == "AI_RESPONSE_UNUSABLE"
        assert isinstance(exc_info.value, RuntimeError)
        if cause is not None:
            assert isinstance(exc_info.value.__cause__, cause)

    @pytest.mark.asyncio
    async def test_detection_with_no_attempts_is_coded(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_max_retries": 0})

        with patch.object(AIService, "_preprocess_image", return_value="base64data"):
            with pytest.raises(AIUnusableResponseError, match="nothing usable"):
                await service.detect_garments("/fake/image.jpg")
