import asyncio
import base64
import io
import json
import logging
import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO, Literal

import httpx
from PIL import Image, ImageOps
from pydantic import BaseModel

from app.config import get_settings
from app.services.garment_detector import DETECTION_EXAMPLE, DetectedGarment, parse_detection
from app.services.photo_grouping import parse_groups
from app.utils.ai_endpoints import endpoint_api_key
from app.utils.errors import Coded
from app.utils.garment_vocabulary import (
    COLORS,
    FITS,
    FORMALITY,
    MATERIAL_WEIGHTS,
    MATERIALS,
    PATTERNS,
    SEASONS,
    SLEEVES,
    STYLES,
    TYPES,
    WEIGHTS,
    normalize_color,
    render_tagging_prompt,
)
from app.utils.locale import language_name
from app.utils.prompts import load_prompt

logger = logging.getLogger(__name__)

AI_RETRY_MAX_BACKOFF_S = 30

# Longest side of the photos sent to the model. The main photo only has to show the garment;
# an extra one can be a care label, whose small print is unreadable at the main photo's size.
MAIN_PHOTO_MAX_PX = 512
EXTRA_PHOTO_MAX_PX = 2048


class _AIProviderResponseError(Coded, RuntimeError):
    code = "AI_PROVIDER_ERROR"


class AIUnusableResponseError(Coded, RuntimeError):
    code = "AI_RESPONSE_UNUSABLE"


class TextGenerationResult(BaseModel):
    content: str
    model: str
    endpoint: str
    truncated: bool = False


class ClothingTags(BaseModel):
    type: str = "unknown"
    subtype: str | None = None
    primary_color: str | None = None
    colors: list[str] = []
    pattern: str | None = None
    material: str | None = None
    style: list[str] = []
    formality: str | None = None
    season: list[str] = []
    fit: str | None = None
    weight: str | None = None
    sleeve: str | None = None
    confidence: float = 0.0
    logprobs_confidence: float | None = None
    description: str | None = None
    raw_response: str | None = None
    # The model's type answer when it fell outside VALID_TYPES. Kept so "the model
    # didn't know" (type missing) stays distinguishable from "the model answered
    # something we don't support" (e.g. "culottes"), which otherwise both read "unknown".
    unrecognized_type: str | None = None

    def has_content(self) -> bool:
        return bool(
            self.type != "unknown"
            or self.unrecognized_type
            or self.subtype
            or self.primary_color
            or self.colors
            or self.pattern
            or self.material
            or self.formality
            or self.style
            or self.season
            or self.fit
            or self.weight
            or self.sleeve
        )


TAGGING_PROMPT = render_tagging_prompt(load_prompt("clothing_analysis"))
DESCRIPTION_PROMPT = load_prompt("clothing_description")
# Appended to both analysis prompts when an item has extra photos (back, fabric, label).
MULTI_VIEW_PROMPT = load_prompt("multi_view")
GROUPING_PROMPT = load_prompt("photo_grouping")
DETECTION_PROMPT = render_tagging_prompt(load_prompt("garment_detection")).replace(
    "<<EXAMPLE>>", json.dumps(DETECTION_EXAMPLE)
)
# Localized replies wrap the sentence in their own script's quotes, which would otherwise
# show inside the quotes the item dialog already draws around the description.
DESCRIPTION_QUOTES = (('"', '"'), ("“", "”"), ("「", "」"), ("『", "』"), ("«", "»"))

# Valid values for validation
VALID_TYPES = set(TYPES)
VALID_COLORS = set(COLORS)
VALID_PATTERNS = set(PATTERNS)
VALID_MATERIALS = set(MATERIALS)
VALID_FORMALITY = set(FORMALITY)
VALID_FIT = set(FITS)
VALID_WEIGHTS = set(WEIGHTS)
VALID_SLEEVES = set(SLEEVES)
VALID_STYLES = set(STYLES)
VALID_SEASONS = set(SEASONS)


def compute_tag_completeness(tags: "ClothingTags") -> float:
    score = 0.0
    if tags.type and tags.type != "unknown":
        score += 0.25
    if tags.primary_color:
        score += 0.20
    if tags.pattern:
        score += 0.15
    if tags.formality:
        score += 0.15
    if tags.material:
        score += 0.10
    if tags.season:
        score += 0.05
    if tags.style:
        score += 0.05
    if tags.colors:
        score += 0.05
    return round(score, 2)


def _message_rejects_logprobs(message: str) -> bool:
    return "logprobs" in message.lower()


def _response_rejects_logprobs(response: httpx.Response) -> bool:
    # Some OpenAI models answer 403 "You are not allowed to request logprobs from this model".
    return response.status_code in (400, 403) and _message_rejects_logprobs(response.text)


def _message_rejects_max_tokens(message: str) -> bool:
    # A server that accepts the field but finds the value too large also names max_tokens.
    # Renaming the field would not help there, so only an unsupported field counts.
    text = message.lower()
    return "max_tokens" in text and ("unsupported parameter" in text or "not supported" in text)


def _response_rejects_max_tokens(response: httpx.Response) -> bool:
    return response.status_code == 400 and _message_rejects_max_tokens(response.text)


# Servers that take one image per request word the refusal differently: Ollama answers
# "vision model only supports a single image per message" (with a 500), vLLM "At most 1
# image(s) may be provided in one request." An error about an image itself (too large, bad
# format) says nothing about how many were sent, so it keeps every photo in the retries.
_MULTIPLE_IMAGES_REJECTION = re.compile(
    r"single image|one image|at most \d+ image|too many images|more than (?:one|\d+) image"
    r"|multiple images|up to \d+ images|(?:only|max(?:imum)?(?: of)?|limit(?: of)?) 1 image",
    re.IGNORECASE,
)


def _message_rejects_multiple_images(message: str) -> bool:
    return _MULTIPLE_IMAGES_REJECTION.search(message) is not None


def _image_part(image_base64: str) -> dict:
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}}


def _analysis_messages(
    prompt: str, main_image: str, extra_images: list[str]
) -> tuple[list, list | None]:
    """The request with every photo, and the main photo alone for an endpoint that takes one
    image per request (None when the main photo is all there is)."""
    # System/user separation for injection protection
    main_only = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": [_image_part(main_image)]},
    ]
    if not extra_images:
        return main_only, None
    every_photo = [
        {"role": "system", "content": f"{prompt}\n\n{MULTI_VIEW_PROMPT}"},
        {"role": "user", "content": [_image_part(image) for image in (main_image, *extra_images)]},
    ]
    return every_photo, main_only


def _can_drop_to_one_image(sent: list, single_image_messages: list | None) -> bool:
    return single_image_messages is not None and sent is not single_image_messages


def _response_body(response: httpx.Response) -> object:
    try:
        return response.json()
    except ValueError as e:
        raise AIUnusableResponseError("AI endpoint answered with a body that is not JSON") from e


def _first_choice(data: object) -> dict:
    try:
        choice = data["choices"][0]
    except (KeyError, IndexError, TypeError) as e:
        raise AIUnusableResponseError("AI endpoint answered without a completion") from e
    if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
        raise AIUnusableResponseError("AI endpoint answered with a completion that has no message")
    return choice


def _provider_error_message(data: object) -> str | None:
    if not isinstance(data, dict) or "error" not in data or "choices" in data:
        return None

    error = data.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            return message
    elif isinstance(error, str) and error.strip():
        return error

    return "provider returned an error response"


# "reasoning model" is skipped because errors about other parameters mention it.
_REASONING_EFFORT_REJECTION = re.compile(r"reasoning(?!\s+models?\b)|think value", re.IGNORECASE)
_REASONING_EFFORT_PARAMS = ("reasoning_effort", "reasoning", "think")


def _error_param(data: object) -> str | None:
    if not isinstance(data, dict):
        return None
    error = data.get("error")
    if not isinstance(error, dict):
        return None
    param = error.get("param")
    return param.strip().lower() if isinstance(param, str) and param.strip() else None


def _message_rejects_reasoning_effort(message: str) -> bool:
    # Servers disagree on how they name the field they are rejecting. OpenAI answers
    # "Unsupported parameter: 'reasoning_effort' ...", while Ollama releases predating the
    # "none" effort level answer `invalid think value: "none" (must be "high", "medium",
    # "low", true, or false)` and never mention reasoning_effort at all. Matching only the
    # OpenAI wording would leave those Ollama users with every request failing, because the
    # default effort is sent on every call and the strip-and-retry would never fire. xAI
    # spells the field "reasoningEffort" whatever the request called it.
    return _REASONING_EFFORT_REJECTION.search(message) is not None


def _provider_error_rejects_reasoning_effort(data: object, message: str) -> bool:
    param = _error_param(data)
    if param is not None:
        return param in _REASONING_EFFORT_PARAMS
    return _message_rejects_reasoning_effort(message)


def _response_rejects_reasoning_effort(response: httpx.Response) -> bool:
    if response.status_code != 400:
        return False
    try:
        data = response.json()
    except ValueError:
        data = None
    param = _error_param(data)
    if param is not None:
        return param in _REASONING_EFFORT_PARAMS
    return _message_rejects_reasoning_effort(response.text)


_CONFIDENCE_FIELDS = {"type", "primary_color", "pattern", "material", "formality"}


def compute_confidence_from_logprobs(logprobs_content: list[dict] | None) -> float | None:
    if not logprobs_content:
        return None

    field_probs: dict[str, list[float]] = {}
    current_key = None
    expect_value = False

    for entry in logprobs_content:
        token = entry.get("token", "")
        logprob = entry.get("logprob", 0)
        prob = math.exp(logprob)
        stripped = token.strip().strip('"').strip("'")

        if stripped in _CONFIDENCE_FIELDS:
            current_key = stripped
            expect_value = False
            continue

        if current_key and ":" in token:
            expect_value = True
            continue

        if expect_value and current_key and stripped and stripped not in ("{", "[", ",", "}", "]"):
            if stripped == "null":
                current_key = None
                expect_value = False
                continue
            if current_key not in field_probs:
                field_probs[current_key] = []
            field_probs[current_key].append(prob)
            current_key = None
            expect_value = False

    if not field_probs:
        return None

    weights = {
        "type": 0.30,
        "primary_color": 0.25,
        "pattern": 0.15,
        "material": 0.15,
        "formality": 0.15,
    }
    total_weight = 0.0
    weighted_sum = 0.0

    for field, probs in field_probs.items():
        w = weights.get(field, 0.1)
        weighted_sum += w * min(probs)
        total_weight += w

    if total_weight == 0:
        return None

    return round(weighted_sum / total_weight, 2)


class AIEndpointConfig:
    """Configuration for an AI endpoint."""

    def __init__(
        self,
        url: str,
        vision_model: str | None = "moondream",
        text_model: str | None = "phi3:mini",
        name: str = "default",
        enabled: bool = True,
        api_key: str | None = None,
    ):
        self.url = url
        # None when the endpoint does not serve that kind of request, so a server hosting only a
        # vision model is skipped for text generation and vice versa.
        self.vision_model = vision_model
        self.text_model = text_model
        self.name = name
        self.enabled = enabled
        self.api_key = api_key


class AIService:
    """Service for AI-powered image analysis and text generation."""

    def __init__(self, endpoints: list[dict] | None = None):
        """
        Initialize AI service with optional custom endpoints.

        Args:
            endpoints: List of endpoint configs from user preferences.
                      If None, empty or switched off by the operator
                      (user_ai_endpoints_enabled), uses default from settings.

        Raises:
            AIDisabledError: backstop when internal AI is disabled; call sites
                should guard with require_internal_ai() first.
        """
        self.settings = get_settings()
        if not self.settings.ai_enabled:
            raise AIDisabledError("Internal AI is disabled; defer to an external agent.")
        self.timeout = self.settings.ai_timeout
        self.api_key = self.settings.ai_api_key

        # Build endpoint list
        self._endpoints: list[AIEndpointConfig] = []

        if endpoints and self.settings.user_ai_endpoints_enabled:
            for ep in endpoints:
                if ep.get("enabled", True):
                    self._endpoints.append(
                        AIEndpointConfig(
                            url=ep["url"],
                            vision_model=ep.get("vision_model", "moondream") or None,
                            text_model=ep.get("text_model", "phi3:mini") or None,
                            name=ep.get("name", "custom"),
                            enabled=True,
                            api_key=endpoint_api_key(ep, self.api_key),
                        )
                    )
            logger.info("Using %d custom AI endpoints", len(self._endpoints))

        # Always add default endpoint as fallback (even if user has custom endpoints)
        # This ensures we can fall back to in-house Ollama if user endpoints are unreachable
        self._endpoints.append(
            AIEndpointConfig(
                url=self.settings.ai_base_url,
                vision_model=self.settings.ai_vision_model,
                text_model=self.settings.ai_text_model,
                name="default",
                api_key=self.api_key,
            )
        )

        # Endpoints (url, model) that refused several images in one request.
        self._single_image_endpoints: set[tuple[str, str]] = set()

        # Legacy properties for backwards compatibility
        self.base_url = self._endpoints[0].url
        self.vision_model = self._endpoints[0].vision_model
        self.text_model = self._endpoints[0].text_model

    @staticmethod
    def _get_headers(endpoint: AIEndpointConfig) -> dict:
        """Headers for a request to this endpoint, with its own key when it has one."""
        headers = {"Content-Type": "application/json"}
        if endpoint.api_key:
            headers["Authorization"] = f"Bearer {endpoint.api_key}"
        return headers

    def _preprocess_image(
        self, image_path: str | Path | BinaryIO, max_size: int = MAIN_PHOTO_MAX_PX
    ) -> str:
        """
        Preprocess image for AI analysis.
        Returns base64-encoded JPEG string.
        """
        with Image.open(image_path) as img:
            # Convert to RGB if necessary
            if img.mode != "RGB":
                img = img.convert("RGB")

            # Auto-orient based on EXIF
            img = ImageOps.exif_transpose(img)

            # Downsize for faster AI processing
            img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)

            # Convert to JPEG bytes
            buffer = io.BytesIO()
            img.save(buffer, format="JPEG", quality=85)
            buffer.seek(0)

            return base64.b64encode(buffer.read()).decode("utf-8")

    def _parse_tags_from_response(self, response_text: str) -> ClothingTags:
        def extract_json(text: str) -> dict | None:
            try:
                return json.loads(text.strip())
            except json.JSONDecodeError:
                pass

            json_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
            if json_match:
                try:
                    return json.loads(json_match.group(1))
                except json.JSONDecodeError:
                    pass

            start_idx = text.find("{")
            if start_idx != -1:
                brace_count = 0
                for i, char in enumerate(text[start_idx:], start_idx):
                    if char == "{":
                        brace_count += 1
                    elif char == "}":
                        brace_count -= 1
                        if brace_count == 0:
                            json_str = text[start_idx : i + 1]
                            try:
                                return json.loads(json_str)
                            except json.JSONDecodeError:
                                break
            return None

        def validate_value(value: str | None, valid_set: set) -> str | None:
            if value is None:
                return None
            value_lower = value.lower().strip()
            if value_lower in valid_set:
                return value_lower
            return None

        def validate_colors(values: object) -> list[str]:
            if not isinstance(values, list):
                return []
            normalized = (normalize_color(v) for v in values if isinstance(v, str))
            return list(dict.fromkeys(c for c in normalized if c))

        def validate_list(values: list, valid_set: set) -> list:
            if not values:
                return []
            return [v.lower().strip() for v in values if v and v.lower().strip() in valid_set]

        data = extract_json(response_text)
        if not data:
            logger.warning(f"Could not parse JSON from AI response: {response_text[:200]}")
            return ClothingTags(raw_response=response_text)

        if isinstance(data, list):
            data = data[0] if data and isinstance(data[0], dict) else {}

        tags = ClothingTags()
        tags.raw_response = response_text

        raw_type = data.get("type")
        item_type = validate_value(raw_type, VALID_TYPES)
        if item_type:
            tags.type = item_type
        else:
            tags.type = "unknown"
            if isinstance(raw_type, str) and raw_type.strip():
                tags.unrecognized_type = raw_type.strip().lower()[:50]
                logger.warning(f"AI returned unsupported item type: {tags.unrecognized_type!r}")

        tags.subtype = data.get("subtype") if data.get("subtype") else None
        raw_primary_color = data.get("primary_color")
        if isinstance(raw_primary_color, str):
            tags.primary_color = normalize_color(raw_primary_color)
        tags.colors = validate_colors(data.get("colors"))
        tags.pattern = validate_value(data.get("pattern"), VALID_PATTERNS)
        tags.material = validate_value(data.get("material"), VALID_MATERIALS)
        tags.formality = validate_value(data.get("formality"), VALID_FORMALITY)
        tags.style = validate_list(data.get("style", []), VALID_STYLES)
        tags.season = validate_list(data.get("season", []), VALID_SEASONS)
        tags.fit = validate_value(data.get("fit"), VALID_FIT)
        tags.weight = validate_value(data.get("weight"), VALID_WEIGHTS)
        # Some fabrics are summer or winter ones by nature, and the model is surer of the fabric
        # than of its weight (it calls tropical wool medium).
        usual_weight = MATERIAL_WEIGHTS.get(tags.material or "")
        if usual_weight in ("light", "heavy"):
            tags.weight = usual_weight
        tags.sleeve = validate_value(data.get("sleeve"), VALID_SLEEVES)
        tags.confidence = compute_tag_completeness(tags)

        logger.info(
            f"Parsed tags: type={tags.type}, color={tags.primary_color}, pattern={tags.pattern}"
        )
        return tags

    async def _call_with_fallback(
        self,
        messages: list,
        task_name: str,
        use_vision_model: bool = True,
        request_logprobs: bool = False,
        single_image_messages: list | None = None,
    ) -> tuple[str | None, Exception | None, list | None]:
        """single_image_messages: the same request with the main photo alone, sent instead
        to an endpoint that refuses several images in one request."""
        last_error = None
        every_endpoint_repeats = True

        for endpoint in self._endpoints:
            model = endpoint.vision_model if use_vision_model else endpoint.text_model
            if not model:
                continue
            logger.info(f"Trying AI endpoint for {task_name}: {endpoint.name}")
            use_logprobs = request_logprobs
            token_limit_param = "max_tokens"
            use_reasoning_effort = bool(self.settings.ai_reasoning_effort)
            current_reasoning_effort = self.settings.ai_reasoning_effort
            # Per endpoint: the next one may well take every photo, while one that refused
            # several in the tags pass gets the main photo straight away in the description pass.
            endpoint_key = (endpoint.url, model)
            current_messages = (
                single_image_messages
                if single_image_messages is not None
                and endpoint_key in self._single_image_endpoints
                else messages
            )

            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
                attempt = 0
                while attempt < self.settings.ai_max_retries:
                    try:
                        request_body = {
                            "model": model,
                            "messages": current_messages,
                            "stream": False,
                            token_limit_param: self.settings.ai_max_tokens,
                        }
                        if use_logprobs:
                            request_body["logprobs"] = True
                            request_body["top_logprobs"] = 3
                        if use_reasoning_effort and current_reasoning_effort:
                            request_body["reasoning_effort"] = current_reasoning_effort

                        response = await client.post(
                            f"{endpoint.url}/chat/completions",
                            headers=self._get_headers(endpoint),
                            json=request_body,
                        )
                        response.raise_for_status()

                        data = _response_body(response)
                        provider_error = _provider_error_message(data)
                        if provider_error is not None:
                            if _can_drop_to_one_image(
                                current_messages, single_image_messages
                            ) and _message_rejects_multiple_images(provider_error):
                                logger.warning(
                                    f"{endpoint.name} takes one image per request for "
                                    f"{task_name}, retrying with the main photo only: "
                                    f"{provider_error}"
                                )
                                self._single_image_endpoints.add(endpoint_key)
                                current_messages = single_image_messages
                                continue
                            if use_logprobs and _message_rejects_logprobs(provider_error):
                                logger.warning(
                                    f"{endpoint.name} rejected logprobs for {task_name}, "
                                    f"retrying without it: {provider_error}"
                                )
                                use_logprobs = False
                                continue
                            if token_limit_param == "max_tokens" and _message_rejects_max_tokens(
                                provider_error
                            ):
                                logger.warning(
                                    f"{endpoint.name} rejected max_tokens for {task_name}, "
                                    f"retrying with max_completion_tokens: {provider_error}"
                                )
                                token_limit_param = "max_completion_tokens"
                                continue
                            if use_reasoning_effort and _provider_error_rejects_reasoning_effort(
                                data, provider_error
                            ):
                                logger.warning(
                                    f"{endpoint.name} rejected reasoning_effort for {task_name}, "
                                    f"retrying without it: {provider_error}"
                                )
                                use_reasoning_effort = False
                                continue
                            raise _AIProviderResponseError(provider_error)
                        choice = _first_choice(data)
                        content = choice["message"].get("content")
                        logprobs_content = None
                        if use_logprobs:
                            lp = choice.get("logprobs")
                            if lp:
                                logprobs_content = lp.get("content")

                        used_model = data.get("model", model)
                        empty_error = _empty_response_error(
                            choice, endpoint.name, used_model, self.settings.ai_max_tokens
                        )
                        if empty_error is None:
                            logger.info(
                                f"AI {task_name} successful via {endpoint.name} "
                                f"(model: {used_model})"
                            )
                            return content, None, logprobs_content

                        last_error = empty_error
                        logger.warning(str(empty_error))
                        action = _empty_response_action(
                            choice, use_reasoning_effort and current_reasoning_effort != "none"
                        )
                        if action == "lower_reasoning":
                            logger.info(
                                f"Retrying {task_name} via {endpoint.name} with "
                                "reasoning_effort='none' to prevent truncation"
                            )
                            current_reasoning_effort = "none"
                            continue
                        if action == "next_endpoint":
                            # Large extra photos can fill the context and cut the answer off.
                            if _can_drop_to_one_image(current_messages, single_image_messages):
                                self._single_image_endpoints.add(endpoint_key)
                                current_messages = single_image_messages
                                continue
                            break

                    except _AIProviderResponseError as e:
                        last_error = e
                        logger.warning(f"Provider error from {endpoint.name}: {e}")
                    except httpx.HTTPStatusError as e:
                        # Some providers (e.g. Gemini's OpenAI-compat endpoint, or Gemini
                        # native without the paid tier) reject the logprobs param outright.
                        # Retry the same attempt without it instead of burning the retry
                        # budget or losing the tags entirely - this doesn't count against
                        # ai_max_retries since it's a capability mismatch, not a transient
                        # failure. The same holds for an endpoint that takes one image per
                        # request, which then gets the main photo alone.
                        if _can_drop_to_one_image(
                            current_messages, single_image_messages
                        ) and _message_rejects_multiple_images(e.response.text):
                            logger.warning(
                                f"{endpoint.name} takes one image per request for "
                                f"{task_name}, retrying with the main photo only: {e}"
                            )
                            self._single_image_endpoints.add(endpoint_key)
                            current_messages = single_image_messages
                            continue
                        if use_logprobs and _response_rejects_logprobs(e.response):
                            logger.warning(
                                f"{endpoint.name} rejected logprobs for {task_name}, "
                                f"retrying without it: {e}"
                            )
                            use_logprobs = False
                            continue
                        if token_limit_param == "max_tokens" and _response_rejects_max_tokens(
                            e.response
                        ):
                            logger.warning(
                                f"{endpoint.name} rejected max_tokens for {task_name}, "
                                f"retrying with max_completion_tokens: {e}"
                            )
                            token_limit_param = "max_completion_tokens"
                            continue
                        if use_reasoning_effort and _response_rejects_reasoning_effort(e.response):
                            logger.warning(
                                f"{endpoint.name} rejected reasoning_effort for {task_name}, "
                                f"retrying without it: {e}"
                            )
                            use_reasoning_effort = False
                            continue
                        last_error = e
                        logger.warning(f"HTTP error from {endpoint.name}: {e}")
                    except httpx.RequestError as e:
                        last_error = e
                        logger.warning(f"Request error from {endpoint.name}: {e}")

                    attempt += 1
                    # A small model can time out or overflow its context on several photos, and
                    # extra photos must not cost the item its analysis.
                    if attempt == self.settings.ai_max_retries - 1 and _can_drop_to_one_image(
                        current_messages, single_image_messages
                    ):
                        logger.warning(
                            f"Last attempt for {task_name} via {endpoint.name}: "
                            "sending the main photo only"
                        )
                        self._single_image_endpoints.add(endpoint_key)
                        current_messages = single_image_messages
                    if attempt < self.settings.ai_max_retries:
                        # Without this the retries fire back to back in milliseconds,
                        # so a rate-limited or restarting endpoint is hit three times
                        # in the same instant and the user's manual retry reproduces
                        # the identical failure.
                        await asyncio.sleep(min(2**attempt, AI_RETRY_MAX_BACKOFF_S))

            every_endpoint_repeats = every_endpoint_repeats and repeats_identically(last_error)

        # An endpoint that failed transiently can answer on a later run, even when the endpoint
        # tried last returned a cutoff that repeats identically.
        if not every_endpoint_repeats and repeats_identically(last_error):
            last_error.retryable = True
        return None, last_error, None

    def _preprocess_extra_images(self, image_paths: Sequence[str | Path]) -> list[str]:
        images = []
        for path in image_paths:
            try:
                images.append(self._preprocess_image(path, EXTRA_PHOTO_MAX_PX))
            except Exception as e:
                # The extra photos only add detail, so one that cannot be read must not
                # cost the item its analysis.
                logger.warning(f"Leaving out an unreadable extra photo {path}: {e}")
        return images

    async def analyze_image(
        self,
        image_path: str | Path,
        *,
        locale: str,
        extra_image_paths: Sequence[str | Path] = (),
    ) -> ClothingTags:
        # PIL preprocessing is CPU-bound and synchronous; run off the event loop so
        # concurrent tagging jobs don't stall each other's in-flight HTTP reads.
        main_image = await asyncio.to_thread(self._preprocess_image, image_path)
        extra_images = await asyncio.to_thread(self._preprocess_extra_images, extra_image_paths)

        messages_tags, single_image_tags = _analysis_messages(
            TAGGING_PROMPT, main_image, extra_images
        )
        messages_desc, single_image_desc = _analysis_messages(
            DESCRIPTION_PROMPT.format(language=language_name(locale)), main_image, extra_images
        )

        tags = ClothingTags()

        # First pass: structured tags with logprobs for real confidence
        tags_content, tags_error, logprobs_content = await self._call_with_fallback(
            messages_tags,
            "tags",
            request_logprobs=True,
            single_image_messages=single_image_tags,
        )
        if tags_content:
            tags = self._parse_tags_from_response(tags_content)
            logprobs_confidence = compute_confidence_from_logprobs(logprobs_content)
            if logprobs_confidence is not None:
                tags.logprobs_confidence = logprobs_confidence

        # Second pass: human-readable description
        description, description_error, _ = await self._call_with_fallback(
            messages_desc, "description", single_image_messages=single_image_desc
        )
        if description:
            description = description.strip()
            for opening, closing in DESCRIPTION_QUOTES:
                if description.startswith(opening) and description.endswith(closing):
                    inner = description[len(opening) : -len(closing)]
                    # A mark inside means the outer two belong to separate quoted spans
                    # (a quoted brand at the start, a quoted colour at the end).
                    if opening not in inner and closing not in inner:
                        description = inner.strip()
                    break
            tags.description = description

        # A partial answer (an unsupported type with its colours, or only a description) is
        # still worth saving, so this fails only when neither pass produced anything usable.
        # Unparseable tag text counts as nothing, because saving it would store a blank item.
        if not tags.has_content() and not description:
            if tags_error is not None:
                # A rerun can still produce the description, so only a cutoff on both passes
                # ends the job without one.
                if repeats_identically(tags_error) and not repeats_identically(description_error):
                    tags_error.retryable = True
                raise tags_error
            if tags_content:
                reason = description_error or "empty description reply"
                raise AIUnusableResponseError(
                    f"AI returned no usable tags and no description: {reason}"
                ) from description_error
            raise description_error or AIUnusableResponseError("AI returned nothing usable")

        return tags

    async def detect_garments(self, image_path: str | Path) -> list[DetectedGarment]:
        """Ask the vision model where each garment in the photo is. Writes nothing.

        Returns no garments when the model finds none or answers with something unreadable;
        raises when no endpoint could be reached at all, so a caller can tell the two apart.
        """
        image_base64 = await asyncio.to_thread(self._preprocess_image, image_path)
        messages = [
            {"role": "system", "content": DETECTION_PROMPT},
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"},
                    },
                ],
            },
        ]
        content, error, _ = await self._call_with_fallback(messages, "garment detection")
        if content is None:
            raise error or AIUnusableResponseError("AI returned nothing usable")
        return parse_detection(content)

    async def group_photos(self, photos: Sequence[bytes | None]) -> list[list[int]]:
        """Positions of the photos that show the same garment, one list per garment with its main
        photo first. A photo that is None or cannot be read is a group of its own.

        Raises when no endpoint could be reached or the answer was unreadable.
        """
        readable: list[tuple[int, str]] = []
        for position, photo in enumerate(photos):
            if photo is None:
                continue
            try:
                encoded = await asyncio.to_thread(self._preprocess_image, io.BytesIO(photo))
            except Exception as e:
                logger.warning(f"Leaving photo {position + 1} out of the grouping: {e}")
                continue
            readable.append((position, encoded))
        if len(readable) < 2:
            return [[position] for position in range(len(photos))]

        parts: list[dict] = []
        for number, (_, encoded) in enumerate(readable, start=1):
            parts += [{"type": "text", "text": f"Photo {number}:"}, _image_part(encoded)]
        content, error, _ = await self._call_with_fallback(
            [{"role": "system", "content": GROUPING_PROMPT}, {"role": "user", "content": parts}],
            "photo grouping",
        )
        if content is None:
            raise error or AIUnusableResponseError("AI returned nothing usable")
        groups = parse_groups(content, len(readable))
        if groups is None:
            raise AIUnusableResponseError(f"AI returned no photo groups: {content[:200]}")

        found = [[readable[index][0] for index in group] for group in groups]
        sent = {position for position, _ in readable}
        alone = [[position] for position in range(len(photos)) if position not in sent]
        return sorted(found + alone, key=min)

    async def check_health(self) -> dict:
        """Check health of all configured AI endpoints."""
        endpoints_health = []

        for endpoint in self._endpoints:
            try:
                async with httpx.AsyncClient(timeout=5, follow_redirects=True) as client:
                    # Try OpenAI-compatible /v1/models endpoint first
                    response = await client.get(
                        f"{endpoint.url}/models", headers=self._get_headers(endpoint)
                    )
                    if response.status_code == 200:
                        data = response.json()
                        # OpenAI format: {"data": [{"id": "model-name", ...}]}
                        models = data.get("data", [])
                        model_names = [m.get("id", "") for m in models]
                        endpoints_health.append(
                            {
                                "name": endpoint.name,
                                "url": endpoint.url,
                                "status": "healthy",
                                "vision_model": endpoint.vision_model,
                                "text_model": endpoint.text_model,
                                "available_models": model_names,
                            }
                        )
                        continue

                    # Fallback: Try Ollama-specific endpoint
                    response = await client.get(
                        endpoint.url.replace("/v1", "/api/tags"),
                        headers=self._get_headers(endpoint),
                    )
                    if response.status_code == 200:
                        models = response.json().get("models", [])
                        model_names = [m.get("name", "") for m in models]
                        endpoints_health.append(
                            {
                                "name": endpoint.name,
                                "url": endpoint.url,
                                "status": "healthy",
                                "vision_model": endpoint.vision_model,
                                "text_model": endpoint.text_model,
                                "available_models": model_names,
                            }
                        )
                    else:
                        endpoints_health.append(
                            {
                                "name": endpoint.name,
                                "url": endpoint.url,
                                "status": "unhealthy",
                                "error": f"HTTP {response.status_code}",
                            }
                        )
            except Exception as e:
                endpoints_health.append(
                    {
                        "name": endpoint.name,
                        "url": endpoint.url,
                        "status": "unhealthy",
                        "error": str(e),
                    }
                )

        # Overall status is healthy if at least one endpoint is healthy
        any_healthy = any(ep["status"] == "healthy" for ep in endpoints_health)
        return {
            "status": "healthy" if any_healthy else "unhealthy",
            "endpoints": endpoints_health,
        }

    async def generate_text(
        self,
        prompt: str,
        system_prompt: str | None = None,
        return_metadata: bool = False,
    ) -> str | TextGenerationResult:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        last_error = None

        for endpoint in self._endpoints:
            if not endpoint.text_model:
                continue
            logger.info(f"Trying text generation via {endpoint.name}")

            token_limit_param = "max_tokens"
            use_reasoning_effort = bool(self.settings.ai_reasoning_effort)
            current_reasoning_effort = self.settings.ai_reasoning_effort

            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
                attempt = 0
                while attempt < self.settings.ai_max_retries:
                    try:
                        request_body = {
                            "model": endpoint.text_model,
                            "messages": messages,
                            "stream": False,
                            "temperature": 0.4,
                            token_limit_param: self.settings.ai_max_tokens,
                        }
                        if use_reasoning_effort and current_reasoning_effort:
                            request_body["reasoning_effort"] = current_reasoning_effort

                        response = await client.post(
                            f"{endpoint.url}/chat/completions",
                            headers=self._get_headers(endpoint),
                            json=request_body,
                        )
                        response.raise_for_status()

                        data = _response_body(response)
                        provider_error = _provider_error_message(data)
                        if provider_error is not None:
                            if token_limit_param == "max_tokens" and _message_rejects_max_tokens(
                                provider_error
                            ):
                                logger.warning(
                                    f"{endpoint.name} rejected max_tokens, "
                                    f"retrying with max_completion_tokens: {provider_error}"
                                )
                                token_limit_param = "max_completion_tokens"
                                continue
                            if use_reasoning_effort and _provider_error_rejects_reasoning_effort(
                                data, provider_error
                            ):
                                logger.warning(
                                    f"{endpoint.name} rejected reasoning_effort, "
                                    f"retrying without it: {provider_error}"
                                )
                                use_reasoning_effort = False
                                continue
                            raise _AIProviderResponseError(provider_error)
                        choice = _first_choice(data)
                        used_model = data.get("model", endpoint.text_model)
                        message = choice["message"]
                        content = message.get("content")

                        empty_error = _empty_response_error(
                            choice, endpoint.name, used_model, self.settings.ai_max_tokens
                        )
                        if empty_error is not None:
                            last_error = empty_error
                            logger.warning(str(last_error))
                            action = _empty_response_action(
                                choice, use_reasoning_effort and current_reasoning_effort != "none"
                            )
                            if action == "lower_reasoning":
                                logger.info(
                                    f"Retrying text generation via {endpoint.name} with "
                                    "reasoning_effort='none' to prevent truncation"
                                )
                                current_reasoning_effort = "none"
                                attempt += 1
                                continue
                            if action == "next_endpoint":
                                break
                            attempt += 1
                            continue

                        logger.info(
                            f"Text generation successful via {endpoint.name} (model: {used_model})"
                        )

                        if return_metadata:
                            return TextGenerationResult(
                                content=content,
                                model=used_model,
                                endpoint=endpoint.name,
                                truncated=choice.get("finish_reason") == "length",
                            )
                        return content

                    except _AIProviderResponseError as e:
                        last_error = e
                        logger.warning(f"Provider error from {endpoint.name}: {e}")
                    except httpx.HTTPStatusError as e:
                        # A rejected parameter is a capability mismatch, not a transient failure,
                        # so these retries don't count against ai_max_retries.
                        if token_limit_param == "max_tokens" and _response_rejects_max_tokens(
                            e.response
                        ):
                            logger.warning(
                                f"{endpoint.name} rejected max_tokens, "
                                f"retrying with max_completion_tokens: {e}"
                            )
                            token_limit_param = "max_completion_tokens"
                            continue
                        if use_reasoning_effort and _response_rejects_reasoning_effort(e.response):
                            logger.warning(
                                f"{endpoint.name} rejected reasoning_effort, retrying without it: {e}"
                            )
                            use_reasoning_effort = False
                            continue
                        last_error = e
                        logger.warning(f"HTTP error from {endpoint.name}: {e}")
                    except httpx.RequestError as e:
                        last_error = e
                        logger.warning(f"Request error from {endpoint.name}: {e}")

                    attempt += 1

        if last_error:
            raise last_error
        raise RuntimeError("Failed to generate text - no endpoints available")


class AIResponseTruncatedError(Coded, RuntimeError):
    """Raised when a model's response was cut off before it produced any output content.

    Reasoning-capable models (e.g. Qwen3, DeepSeek-R1) return their chain-of-thought in a
    separate ``reasoning_content`` field, distinct from ``content``. If that reasoning
    consumes the entire completion token budget, the API reports ``finish_reason ==
    "length"`` with an empty ``content`` string. Downstream JSON parsing of an empty
    string then fails with an unhelpful message, which used to get swallowed into a
    generic "AI service is not available" error even though the endpoint responded
    successfully. This error preserves the real cause so callers can surface it.

    ``retryable`` is False for a length cutoff, because the same request under the same token
    budget is cut off again, so the tagging worker fails the job instead of rerunning it.
    """

    code = "AI_RESPONSE_EMPTY"

    def __init__(self, message: str, *, retryable: bool = True, max_tokens: int = 0):
        super().__init__(message, max_tokens=max_tokens)
        self.retryable = retryable
        self.max_tokens = max_tokens


def repeats_identically(error: BaseException | None) -> bool:
    return isinstance(error, AIResponseTruncatedError) and not error.retryable


def _reasoning_text(message: dict) -> str | None:
    return message.get("reasoning_content") or message.get("reasoning")


def _empty_response_action(
    choice: dict, can_lower_reasoning: bool
) -> Literal["lower_reasoning", "next_endpoint", "retry"]:
    # Dropping straight to no reasoning avoids replaying the same truncated request, which
    # is what turned a single slow call into a multi-minute hang. A length cutoff with
    # reasoning already at its floor is deterministic, so retrying only multiplies the wait;
    # any other empty response can be transient and keeps the normal retry budget.
    if can_lower_reasoning and _reasoning_text(choice["message"]):
        return "lower_reasoning"
    if choice.get("finish_reason") == "length":
        return "next_endpoint"
    return "retry"


def _empty_response_error(
    choice: dict, endpoint_name: str, used_model: str, max_tokens: int
) -> AIResponseTruncatedError | None:
    message = choice["message"]
    content = message.get("content")
    if content and content.strip():
        return None

    finish_reason = choice.get("finish_reason")
    reasoning = _reasoning_text(message)
    if finish_reason == "length" and reasoning:
        detail = (
            "its reasoning/thinking output consumed the entire "
            "completion token budget before it produced a response"
        )
    elif finish_reason == "length":
        detail = "the response was cut off before any content was generated"
    else:
        detail = f"finish_reason={finish_reason!r}"

    return AIResponseTruncatedError(
        f"{endpoint_name} (model: {used_model}) returned an empty response: {detail}. "
        f"Try raising AI_MAX_TOKENS (currently {max_tokens}) or disabling extended "
        "thinking/reasoning mode for this model.",
        retryable=finish_reason != "length",
        max_tokens=max_tokens,
    )


class AIDisabledError(RuntimeError):
    """Raised when an internal AI client is requested while that capability is off."""


def require_internal_ai(capability: Literal["vision", "text"]) -> None:
    """Raise AIDisabledError if the given internal-AI capability is disabled.

    Call before constructing AIService directly so deferred work never builds a
    client or reaches a provider.
    """
    settings = get_settings()
    enabled = (
        settings.effective_ai_vision_enabled
        if capability == "vision"
        else settings.effective_ai_text_enabled
    )
    if not enabled:
        raise AIDisabledError(
            f"Internal AI {capability} is disabled "
            f"(AI_INTERNAL_ENABLED / AI_{capability.upper()}_ENABLED=false). "
            "Defer this work to an external agent."
        )


# Singleton instance
_ai_service: AIService | None = None


def get_ai_service() -> AIService:
    """Return the shared AIService, or raise AIDisabledError if internal AI is off."""
    if not get_settings().ai_enabled:
        raise AIDisabledError("Internal AI is disabled; defer to an external agent.")
    global _ai_service
    if _ai_service is None:
        _ai_service = AIService()
    return _ai_service
