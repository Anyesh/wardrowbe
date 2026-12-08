from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.services.ai_service import (
    AIResponseTruncatedError,
    AIService,
    AIUnusableResponseError,
    ClothingTags,
    _message_rejects_reasoning_effort,
    _message_rejects_temperature,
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
            tags = await service.analyze_image("unused.jpg", locale=locale)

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
            await service.analyze_image("unused.jpg", locale="unexpected")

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
            tags = await service.analyze_image("unused.jpg", locale="en")

        assert tags.description == expected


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


class TestTagReplyExtraction:
    @pytest.mark.parametrize(
        "reply",
        [
            'Sure! Here is the JSON for {this item}: {"type": "shirt", "primary_color": "blue"} '
            "Hope that helps {smile}.",
            'Result: {"type": "shirt", "primary_color": "blue", "description": "has a } in it"} done',
            '{note: this is a shirt}\n```json\n{"type": "shirt", "primary_color": "blue"}\n```',
        ],
    )
    def test_braces_in_prose_do_not_hide_the_tags(self, reply):
        tags = AIService()._parse_tags_from_response(reply)
        assert tags.type == "shirt"
        assert tags.primary_color == "blue"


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
                await service.analyze_image("/fake/image.jpg", locale="en")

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
            tags = await service.analyze_image("/fake/image.jpg", locale="en")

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


class TestTextTemperature:
    @staticmethod
    def _success_response() -> httpx.Response:
        return _mock_response(
            {
                "model": "hosted-model",
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            }
        )

    @pytest.mark.asyncio
    async def test_generate_text_sends_default_temperature(self):
        service = AIService()

        with patch("httpx.AsyncClient.post", return_value=self._success_response()) as mock_post:
            await service.generate_text("suggest an outfit")

        assert mock_post.call_args.kwargs["json"]["temperature"] == 0.4

    @pytest.mark.asyncio
    async def test_generate_text_sends_configured_temperature(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_text_temperature": 1.0})

        with patch("httpx.AsyncClient.post", return_value=self._success_response()) as mock_post:
            await service.generate_text("suggest an outfit")

        assert mock_post.call_args.kwargs["json"]["temperature"] == 1.0

    @pytest.mark.asyncio
    async def test_generate_text_omits_temperature_when_unset(self):
        service = AIService()
        service.settings = service.settings.model_copy(update={"ai_text_temperature": None})

        with patch("httpx.AsyncClient.post", return_value=self._success_response()) as mock_post:
            await service.generate_text("suggest an outfit")

        assert "temperature" not in mock_post.call_args.kwargs["json"]

    @pytest.mark.parametrize("raw", ["none", "None", " off ", "omit"])
    def test_none_like_values_disable_temperature(self, raw):
        assert Settings(ai_text_temperature=raw).ai_text_temperature is None

    @pytest.mark.parametrize("raw", ["", "  "])
    def test_empty_value_keeps_the_default(self, raw):
        assert Settings(ai_text_temperature=raw).ai_text_temperature == 0.4

    def test_empty_environment_value_keeps_the_default(self, monkeypatch):
        monkeypatch.setenv("AI_TEXT_TEMPERATURE", "")
        assert Settings().ai_text_temperature == 0.4

    @pytest.mark.parametrize("raw", ["-0.1", "2.5", -1, 3])
    def test_out_of_range_values_are_rejected_at_startup(self, raw):
        with pytest.raises(ValidationError):
            Settings(ai_text_temperature=raw)

    @pytest.mark.parametrize("raw", ["0", "2", 1.0])
    def test_range_bounds_are_accepted(self, raw):
        assert Settings(ai_text_temperature=raw).ai_text_temperature == float(raw)

    def test_numeric_string_is_parsed(self):
        assert Settings(ai_text_temperature="0.7").ai_text_temperature == 0.7


class TestOpenAIReasoningModels:
    @staticmethod
    def _openai_error(message: str, param: str, code: str, status_code: int = 400):
        return _mock_response(
            {
                "error": {
                    "message": message,
                    "type": "invalid_request_error",
                    "param": param,
                    "code": code,
                }
            },
            status_code=status_code,
        )

    @classmethod
    def _max_tokens_rejected(cls) -> httpx.Response:
        return cls._openai_error(
            "Unsupported parameter: 'max_tokens' is not supported with this model. "
            "Use 'max_completion_tokens' instead.",
            "max_tokens",
            "unsupported_parameter",
        )

    @classmethod
    def _temperature_rejected(cls) -> httpx.Response:
        return cls._openai_error(
            "Unsupported value: 'temperature' does not support 0.4 with this model. "
            "Only the default (1) value is supported.",
            "temperature",
            "unsupported_value",
        )

    @staticmethod
    def _success() -> httpx.Response:
        return _mock_response(
            {
                "model": "gpt-6.1-terra",
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            }
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["text", "tags"])
    async def test_retries_with_max_completion_tokens_after_rejection(self, path):
        service = AIService()
        responses = [self._max_tokens_rejected(), self._success()]

        with patch("httpx.AsyncClient.post", side_effect=responses) as mock_post:
            assert await _complete(service, path) == "ok"

        first, second = (call.kwargs["json"] for call in mock_post.call_args_list)
        assert first["max_tokens"] == service.settings.ai_max_tokens
        assert "max_tokens" not in second
        assert second["max_completion_tokens"] == service.settings.ai_max_tokens
        assert second["reasoning_effort"] == "none"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["text", "tags"])
    async def test_keeps_max_completion_tokens_on_later_attempts(self, path):
        service = AIService()
        responses = [
            self._max_tokens_rejected(),
            _mock_response({"error": {"message": "overloaded"}}, status_code=503),
            self._success(),
        ]

        with (
            patch("httpx.AsyncClient.post", side_effect=responses) as mock_post,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            assert await _complete(service, path) == "ok"

        assert "max_tokens" not in mock_post.call_args_list[2].kwargs["json"]

    @pytest.mark.asyncio
    async def test_generate_text_survives_every_parameter_being_rejected(self):
        service = AIService()
        responses = [
            self._max_tokens_rejected(),
            self._temperature_rejected(),
            TestReasoningEffort._reasoning_effort_rejected_response(),
            _mock_response({"error": {"message": "overloaded"}}, status_code=503),
            self._success(),
        ]

        with (
            patch("httpx.AsyncClient.post", side_effect=responses) as mock_post,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            assert await service.generate_text("suggest an outfit") == "ok"

        assert mock_post.call_count == 5

    @pytest.mark.parametrize(
        "message",
        [
            "Unsupported value: 'temperature' does not support 0.4 with this model.",
            "temperature is deprecated for this model",
        ],
    )
    def test_temperature_rejection_is_recognised(self, message):
        assert _message_rejects_temperature(message)

    def test_a_message_that_only_quotes_the_prompt_is_not_a_temperature_rejection(self):
        assert not _message_rejects_temperature(
            "Invalid request: content filter blocked the prompt (weather: temperature 18C)"
        )

    @pytest.mark.parametrize(
        "message",
        [
            "Unsupported parameter: 'max_tokens' is not supported with this model. "
            "Use 'max_completion_tokens' instead.",
            "Unsupported parameter: 'logprobs' is not supported with this model.",
            "Unsupported value: 'temperature' does not support 0.4 with this model.",
        ],
    )
    def test_other_parameter_errors_are_not_reasoning_effort_rejections(self, message):
        assert not _message_rejects_reasoning_effort(message)

    def test_reasoning_effort_rejection_is_still_recognised(self):
        assert _message_rejects_reasoning_effort(
            "Unsupported parameter: 'reasoning_effort' is not supported with this model."
        )

    @pytest.mark.asyncio
    async def test_retries_without_logprobs_after_403(self):
        service = AIService()
        responses = [
            self._openai_error(
                "Unsupported parameter: 'logprobs' is not supported with this model.",
                "logprobs",
                "unsupported_parameter",
                status_code=403,
            ),
            self._success(),
        ]

        with patch("httpx.AsyncClient.post", side_effect=responses) as mock_post:
            content, error, _ = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags", request_logprobs=True
            )

        assert error is None
        assert content == "ok"
        assert mock_post.call_count == 2
        assert "logprobs" not in mock_post.call_args_list[1].kwargs["json"]

    @pytest.mark.asyncio
    async def test_a_403_about_something_else_is_not_retried_as_logprobs(self):
        service = AIService()
        forbidden = self._openai_error("Project does not have access", "", "forbidden", 403)

        with (
            patch("httpx.AsyncClient.post", return_value=forbidden) as mock_post,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            content, error, _ = await service._call_with_fallback(
                [{"role": "user", "content": "tag this"}], "tags", request_logprobs=True
            )

        assert content is None
        assert isinstance(error, httpx.HTTPStatusError)
        assert mock_post.call_count == service.settings.ai_max_retries

    @pytest.mark.asyncio
    async def test_generate_text_retries_without_temperature_after_rejection(self):
        service = AIService()
        responses = [self._temperature_rejected(), self._success()]

        with patch("httpx.AsyncClient.post", side_effect=responses) as mock_post:
            assert await service.generate_text("suggest an outfit") == "ok"

        first, second = (call.kwargs["json"] for call in mock_post.call_args_list)
        assert first["temperature"] == 0.4
        assert "temperature" not in second

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["text", "tags"])
    async def test_http_error_body_is_logged_truncated(self, path, caplog):
        service = AIService()
        long_message = "bad request " + "x" * 2000
        rejected = _mock_response({"error": {"message": long_message}}, status_code=400)

        with (
            caplog.at_level("WARNING", logger="app.services.ai_service"),
            patch("httpx.AsyncClient.post", return_value=rejected),
            patch("asyncio.sleep", new=AsyncMock()),
            pytest.raises(httpx.HTTPStatusError),
        ):
            await _complete(service, path)

        logged = [r.getMessage() for r in caplog.records if "HTTP error" in r.getMessage()]
        assert logged
        assert all("bad request" in line for line in logged)
        assert all(len(line) < 1000 for line in logged)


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
