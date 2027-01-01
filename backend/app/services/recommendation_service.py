import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from random import Random
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.item import ClothingItem, ItemStatus
from app.models.learning import ItemPairScore, UserLearningProfile
from app.models.outfit import (
    FamilyOutfitRating,
    Outfit,
    OutfitItem,
    OutfitSource,
    OutfitStatus,
    TimeOfDay,
    UserFeedback,
)
from app.models.preference import UserPreference
from app.models.user import User
from app.services.ai_service import (
    AIResponseTruncatedError,
    AIService,
    TextGenerationResult,
    require_internal_ai,
)
from app.services.home_service import kept_at_home
from app.services.item_scorer import (
    rain_likely,
    rank_by_fit,
    score_items,
    scoring_temp_range,
    season_for_user,
    stays_above_hot_threshold,
    temperature_band,
)
from app.services.suggestion_cache import pop_suggestion, push_suggestions
from app.services.weather_service import (
    GeocodingServiceError,
    WeatherData,
    WeatherService,
    WeatherServiceError,
)
from app.utils.clothing import (
    can_complete_outfit,
    canonical_item_order,
    deduplicate_by_body_slot,
    fill_missing_regions,
    has_wearable_piece,
    missing_regions,
    remove_layered_top,
    remove_legwear,
)
from app.utils.errors import Coded, CodedValueError
from app.utils.garment_vocabulary import ITEM_ROLE, render_outfit_prompt
from app.utils.outfit_style import outfit_conflicts, outfit_doubts
from app.utils.preference_defaults import (
    DEFAULT_LAYERING_PREFERENCE,
    DEFAULT_TEMPERATURE_SENSITIVITY,
)
from app.utils.prompts import (
    PAIRS_WELL_WITH,
    load_prompt,
    picked_item_ids,
    with_outfit_language,
)
from app.utils.timezone import get_user_now, get_user_today

logger = logging.getLogger(__name__)

# How far the temperature may drift before a cached option, picked by the AI for the old
# reading, is regenerated rather than served.
CACHED_SUGGESTION_TEMP_TOLERANCE = 3.0
# Outerwear is asked for a little above the temperature at which the user counts as cold.
OUTERWEAR_MARGIN = 4.0
# From here up a heavy coat is out of place whatever the user's own thresholds are.
MILD_FROM = 17.0
REPEAT_ROLES = {"footwear", "bottom", "outer_layer", "full_body", "suit"}
# A clash outweighs a doubt plus a repeated pair of shoes.
CLASH_DEMERITS = 3
# A malformed answer is usually one stray quote, so a second try nearly always parses.
PARSE_ATTEMPTS = 2
INCOMPLETE_OUTFIT_ERROR = "AI suggested an outfit that cannot be completed from your wardrobe"

SINGLE_OUTFIT_FORMAT = (
    "Respond with valid JSON:\n"
    '{{"items": [item numbers], "headline": "Short catchy outfit title (max 5 words)", '
    '"highlights": ["One short sentence each — vary your reasoning across color, texture, '
    'proportion, occasion, weather, or time of day"], '
    '"styling_tip": "One specific, actionable styling detail — do not suggest rolling up '
    'sleeves every time, vary your advice"}}'
)


def get_time_of_day(user: User) -> TimeOfDay:
    hour = get_user_now(user).hour
    if 6 <= hour < 12:
        return TimeOfDay.morning
    elif 12 <= hour < 17:
        return TimeOfDay.afternoon
    elif 17 <= hour < 21:
        return TimeOfDay.evening
    else:
        return TimeOfDay.night


def format_temp_range_text(weather: WeatherData) -> str:
    temp_range = scoring_temp_range(weather)
    if temp_range is None:
        return ""
    low, high = temp_range
    return (
        f"- Temperature ahead ranges from {low:.1f}°C to {high:.1f}°C, a large swing, "
        "favour adaptable layers that work at both ends."
    )


def order_options(
    options: list[tuple[dict, list[UUID]]],
    item_type_map: dict[UUID, str],
    tags_by_id: dict[UUID, dict],
) -> list[tuple[dict, list[UUID]]]:
    """Put the options in the order to show them: the most coherent and least repetitive first.

    Every option stays in the list, so one that clashes is still shown when nothing better is left.

    Tops do not count as repeats, since the prompt already asks for different ones. The AI's own
    order settles the ties.
    """
    remaining = list(options)
    ordered: list[tuple[dict, list[UUID]]] = []
    shown: set[UUID] = set()

    def demerits(option: tuple[dict, list[UUID]]) -> int:
        pieces = [(item_type_map[i], tags_by_id[i]) for i in option[1]]
        clashes = len(outfit_conflicts(pieces)) * CLASH_DEMERITS
        return clashes + len(outfit_doubts(pieces)) + len(shown & set(option[1]))

    while remaining:
        best = min(remaining, key=demerits)
        remaining.remove(best)
        ordered.append(best)
        shown |= {i for i in best[1] if ITEM_ROLE.get(item_type_map[i]) in REPEAT_ROLES}
    return ordered


def format_outerwear_text(weather: WeatherData, preferences: UserPreference | None) -> str:
    if temperature_band(weather.feels_like - OUTERWEAR_MARGIN, preferences) == "cold":
        return (
            "- It is cold out: every option needs a jacket, a coat or a blazer if the list has "
            "one, and no short sleeves on their own. A sweater or cardigan goes under a jacket, a "
            "coat or a heavy-weight blazer rather than a light one."
        )
    coolest = weather.feels_like
    if weather.window_min is not None:
        coolest = min(coolest, weather.window_min)
    if coolest >= MILD_FROM and not rain_likely(weather):
        return (
            "- It is mild or warm: no parka, coat or heavy-weight jacket, and most looks need no "
            "outer layer at all."
        )
    return ""


def suggestion_context(
    weather: WeatherData,
    time_of_day: TimeOfDay,
    preferences: UserPreference | None,
    body_measurements: dict | None,
    locale: str,
) -> dict:
    return {
        "temps": [weather.temperature, weather.feels_like, *(scoring_temp_range(weather) or ())],
        "condition": weather.condition,
        "rain_likely": rain_likely(weather),
        "time_of_day": str(time_of_day),
        "preferences": str(preferences.updated_at) if preferences else None,
        # A digest, so that personal measurements are not copied into Redis.
        "body_measurements": hashlib.sha256(
            json.dumps(body_measurements, sort_keys=True).encode()
        ).hexdigest(),
        # The cached text is already written, so it cannot follow a change of language.
        "locale": locale,
    }


def cached_suggestion_fits(
    cached: dict | None, current: dict, preferences: UserPreference | None
) -> bool:
    if not cached:
        return False
    if any(
        key not in cached or cached[key] != value
        for key, value in current.items()
        if key != "temps"
    ):
        return False
    then, now = cached.get("temps") or [], current["temps"]
    return len(then) == len(now) and all(
        abs(a - b) <= CACHED_SUGGESTION_TEMP_TOLERANCE
        and temperature_band(a, preferences) == temperature_band(b, preferences)
        for a, b in zip(then, now, strict=True)
    )


def resolve_outfit_items(
    outfit_data: dict,
    number_map: dict[int, UUID],
    item_type_map: dict[UUID, str],
    mandatory_item_ids: set[UUID] | None,
    hot_day: bool,
) -> list[UUID]:
    valid_ids = picked_item_ids(outfit_data.get("items"), number_map)

    numbered = set(number_map.values())
    for mid in mandatory_item_ids or ():
        if mid in numbered and mid not in valid_ids:
            logger.info(f"Adding missing mandatory item {mid} to outfit")
            valid_ids.insert(0, mid)

    valid_ids = deduplicate_by_body_slot(
        valid_ids, item_type_map, mandatory_item_ids=mandatory_item_ids
    )
    # Prompt wording alone does not keep small models from adding tights or a sweater over
    # a tee on a hot day; pieces the user asked for stay.
    if hot_day:
        valid_ids = remove_legwear(valid_ids, item_type_map, mandatory_item_ids or set())
        valid_ids = remove_layered_top(valid_ids, item_type_map, mandatory_item_ids or set())
    return valid_ids


def fill_best_partial(
    partials: list[tuple[dict, list[UUID]]],
    ranked_ids: list[UUID],
    item_type_map: dict[UUID, str],
) -> tuple[dict, list[UUID]] | None:
    filled = [
        (outfit_data, item_ids, fill_missing_regions(item_ids, ranked_ids, item_type_map))
        for outfit_data, item_ids in partials
    ]
    completed = [f for f in filled if not missing_regions(f[2], item_type_map)]
    if not completed:
        return None
    # Prefer the option the fill changes least, because the AI's own picks are better
    # matched than anything added here.
    outfit_data, picked, item_ids = min(completed, key=lambda f: len(f[2]) - len(f[1]))
    # The headline and styling tip were written for the AI's picks alone, so the saved
    # response says which pieces it never chose.
    outfit_data["_filled_item_ids"] = [str(iid) for iid in item_ids if iid not in picked]
    return outfit_data, item_ids


@dataclass
class RecommendationContext:
    user: User
    preferences: UserPreference | None
    weather: WeatherData
    occasion: str
    exclude_items: list[UUID]
    include_items: list[UUID]


RECOMMENDATION_PROMPT = render_outfit_prompt(load_prompt("recommendation"))


class RecommendationService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.weather_service = WeatherService()

    async def get_candidate_items(
        self,
        user: User,
        weather: WeatherData,
        occasion: str,
        preferences: UserPreference | None,
        exclude_items: list[UUID],
    ) -> list[ClothingItem]:
        query = select(ClothingItem).where(
            and_(
                ClothingItem.user_id == user.id,
                ClothingItem.status == ItemStatus.ready,
                ClothingItem.is_archived.is_(False),
                kept_at_home(user.current_home_id),
            )
        )

        result = await self.db.execute(query)
        items = list(result.scalars().all())

        if not items:
            return []

        items = [i for i in items if not i.needs_wash]
        items = [i for i in items if i.type and i.type != "unknown"]

        if exclude_items:
            exclude_set = set(exclude_items)
            items = [i for i in items if i.id not in exclude_set]

        if preferences and preferences.excluded_item_ids:
            excluded = set(preferences.excluded_item_ids)
            items = [i for i in items if i.id not in excluded]

        return items

    async def _has_items_elsewhere(self, user: User) -> bool:
        if user.current_home_id is None:
            return False
        found = await self.db.scalar(
            select(ClothingItem.id)
            .where(
                ClothingItem.user_id == user.id,
                ClothingItem.is_archived.is_(False),
                ClothingItem.home_id.is_not(None),
                ClothingItem.home_id != user.current_home_id,
            )
            .limit(1)
        )
        return found is not None

    async def _get_recently_worn_dates(self, user: User) -> dict[UUID, date]:
        result = await self.db.execute(
            select(ClothingItem.id, ClothingItem.last_worn_at).where(
                and_(
                    ClothingItem.user_id == user.id,
                    ClothingItem.last_worn_at.is_not(None),
                )
            )
        )
        return {row[0]: row[1] for row in result.all()}

    async def _get_today_rejected_item_ids(self, user: User, occasion: str) -> set[UUID]:
        user_today = get_user_today(user)
        result = await self.db.execute(
            select(OutfitItem.item_id)
            .join(Outfit, OutfitItem.outfit_id == Outfit.id)
            .where(
                and_(
                    Outfit.user_id == user.id,
                    Outfit.status == OutfitStatus.rejected,
                    Outfit.scheduled_for == user_today,
                    Outfit.occasion == occasion,
                )
            )
            .distinct()
        )
        return set(result.scalars().all())

    async def _get_recently_worn_outfit_combinations(
        self, user: User, days: int = 7
    ) -> set[frozenset[UUID]]:
        if days <= 0:
            return set()

        user_today = get_user_today(user)
        cutoff_date = user_today - timedelta(days=days)

        query = (
            select(Outfit)
            .join(UserFeedback, Outfit.id == UserFeedback.outfit_id)
            .where(
                and_(
                    Outfit.user_id == user.id,
                    UserFeedback.worn_at >= cutoff_date,
                )
            )
            .options(selectinload(Outfit.items))
        )

        result = await self.db.execute(query)
        worn_outfits = list(result.scalars().all())

        combinations = set()
        for outfit in worn_outfits:
            item_ids = frozenset(outfit_item.item_id for outfit_item in outfit.items)
            if len(item_ids) >= 2:
                combinations.add(item_ids)

        logger.info(f"Found {len(combinations)} worn outfit combinations in last {days} days")
        return combinations

    async def _get_recently_suggested_outfit_combinations(
        self, user: User, hours: int = 12
    ) -> set[frozenset[UUID]]:
        if hours <= 0:
            return set()

        cutoff_time = datetime.now(UTC) - timedelta(hours=hours)

        query = (
            select(Outfit)
            .where(
                and_(
                    Outfit.user_id == user.id,
                    Outfit.created_at >= cutoff_time,
                )
            )
            .order_by(Outfit.created_at.desc())
            .limit(10)
            .options(selectinload(Outfit.items))
        )

        result = await self.db.execute(query)
        recent_outfits = list(result.scalars().all())

        combinations = set()
        for outfit in recent_outfits:
            item_ids = frozenset(outfit_item.item_id for outfit_item in outfit.items)
            if len(item_ids) >= 2:
                combinations.add(item_ids)

        return combinations

    def _format_items_for_prompt(
        self,
        scored_items: list,
        good_pairs: dict[UUID, list[UUID]],
        user_today: date,
    ) -> tuple[str, dict[int, UUID]]:
        lines = []
        number_map: dict[int, UUID] = {}

        items_with_numbers: list[tuple[int, ClothingItem]] = []
        for i, si in enumerate(scored_items, 1):
            item = si.item if hasattr(si, "item") else si
            number_map[i] = item.id
            items_with_numbers.append((i, item))

        id_to_number = {item.id: num for num, item in items_with_numbers}

        for num, item in items_with_numbers:
            parts = []

            item_type = item.type or "item"
            if item.subtype:
                parts.append(f"{item.subtype} ({item_type})")
            else:
                parts.append(item_type)

            if item.colors and len(item.colors) > 1:
                parts.append(f"colors: {', '.join(item.colors)}")
            elif item.primary_color:
                parts.append(item.primary_color)

            if item.pattern and item.pattern != "solid":
                parts.append(item.pattern)

            item_size = getattr(item, "size", None)
            if item_size:
                parts.append(f"size {item_size}")

            if item.material:
                parts.append(item.material)

            if item.formality:
                parts.append(item.formality)

            if item.style:
                parts.append(f"style: {', '.join(item.style)}")

            if item.season:
                parts.append(f"season: {', '.join(item.season)}")

            fit = item.tags.get("fit") if item.tags else None
            if fit:
                parts.append(f"{fit} fit")
            for key, wording in (("weight", "{}-weight fabric"), ("sleeve", "{} sleeves")):
                value = item.tags.get(key) if item.tags else None
                if value:
                    parts.append("sleeveless" if value == "sleeveless" else wording.format(value))

            if item.name:
                parts.insert(0, f'"{item.name}"')

            # Recency annotation
            if item.last_worn_at:
                days_ago = (user_today - item.last_worn_at).days
                if 0 <= days_ago <= 14:
                    parts.append(f"worn {days_ago} days ago")
            else:
                parts.append("never worn")

            # Pair annotation
            partners = good_pairs.get(item.id, [])
            if partners:
                pair_nums = sorted([id_to_number[p] for p in partners if p in id_to_number])[:3]
                if pair_nums:
                    refs = ", ".join(f"[{n}]" for n in pair_nums)
                    parts.append(f"{PAIRS_WELL_WITH} {refs}")

            line = f"[{num}] {' | '.join(parts)}"
            lines.append(line)

        return "\n".join(lines), number_map

    def _format_mandatory_items_section(
        self,
        mandatory_item_ids: list[UUID] | None,
        id_to_number: dict[int, UUID],
    ) -> str:
        if not mandatory_item_ids:
            return ""

        uuid_to_number = {v: k for k, v in id_to_number.items()}
        mandatory_numbers = []
        for item_id in mandatory_item_ids:
            if item_id in uuid_to_number:
                mandatory_numbers.append(uuid_to_number[item_id])

        if not mandatory_numbers:
            return ""

        mandatory_numbers_sorted = sorted(mandatory_numbers)
        mandatory_refs = ", ".join(f"[{n}]" for n in mandatory_numbers_sorted)
        return (
            f"MANDATORY ITEMS (MUST include in every outfit):\n"
            f"The following items are already selected and MUST appear in all outfit suggestions: {mandatory_refs}\n\n"
            f"Complete each outfit with complementary pieces from the available items above. "
            f"Every generated outfit option MUST include all mandatory items listed above ({mandatory_refs})."
        )

    def _format_preferences_for_prompt(
        self,
        preferences: UserPreference | None,
        learned_prefs: dict | None = None,
        worn_combinations: set[frozenset[UUID]] | None = None,
        number_map: dict[int, UUID] | None = None,
        occasion: str | None = None,
        body_measurements: dict | None = None,
    ) -> str:
        lines = []

        if body_measurements:
            m = body_measurements
            body_parts = []
            if m.get("height"):
                body_parts.append(f"height {m['height']}cm")
            if m.get("weight"):
                body_parts.append(f"weight {m['weight']}kg")
            if m.get("chest"):
                body_parts.append(f"chest {m['chest']}cm")
            if m.get("waist"):
                body_parts.append(f"waist {m['waist']}cm")
            if m.get("hips"):
                body_parts.append(f"hips {m['hips']}cm")
            if m.get("inseam"):
                body_parts.append(f"inseam {m['inseam']}cm")
            if m.get("shirt_size"):
                body_parts.append(f"shirt size {m['shirt_size']}")
            if m.get("pants_size"):
                body_parts.append(f"pants size {m['pants_size']}")
            if m.get("dress_size"):
                body_parts.append(f"dress size {m['dress_size']}")
            if m.get("shoe_size"):
                body_parts.append(f"shoe size {m['shoe_size']}")
            if body_parts:
                lines.append(f"- Body: {', '.join(body_parts)}")

        if preferences:
            if preferences.color_favorites:
                lines.append(f"- Favorite colors: {', '.join(preferences.color_favorites)}")
            if preferences.color_avoid:
                lines.append(f"- Colors to avoid: {', '.join(preferences.color_avoid)}")
            if preferences.style_profile:
                profile = preferences.style_profile
                strong = sorted(
                    [(k, v) for k, v in profile.items() if isinstance(v, (int, float)) and v > 60],
                    key=lambda x: x[1],
                    reverse=True,
                )
                weak = [k for k, v in profile.items() if isinstance(v, (int, float)) and v < 30]
                if strong:
                    desc = ", ".join(f"{k} ({v}%)" for k, v in strong)
                    lines.append(f"- Preferred styles: {desc}")
                if weak:
                    lines.append(f"- Less preferred styles: {', '.join(weak)}")
            if preferences.variety_level:
                lines.append(f"- Variety preference: {preferences.variety_level}")
            if (
                preferences.layering_preference
                and preferences.layering_preference != DEFAULT_LAYERING_PREFERENCE
            ):
                lines.append(f"- Layering preference: {preferences.layering_preference}")
            if (
                preferences.temperature_sensitivity
                and preferences.temperature_sensitivity != DEFAULT_TEMPERATURE_SENSITIVITY
            ):
                lines.append(
                    f"- Temperature sensitivity: {preferences.temperature_sensitivity} "
                    f"(user {'feels cold/hot easily' if preferences.temperature_sensitivity == 'high' else 'tolerates temperature extremes well'})"
                )

        if learned_prefs:
            if learned_prefs.get("learned_favorite_colors"):
                colors = learned_prefs["learned_favorite_colors"]
                lines.append(f"- Learned favorite colors (from feedback): {', '.join(colors)}")
            if learned_prefs.get("learned_avoid_colors"):
                colors = learned_prefs["learned_avoid_colors"]
                lines.append(f"- Learned colors to avoid (from feedback): {', '.join(colors)}")
            if learned_prefs.get("learned_preferred_styles"):
                styles = learned_prefs["learned_preferred_styles"]
                lines.append(f"- Learned preferred styles: {', '.join(styles)}")

            if occasion and learned_prefs.get("occasion_insights"):
                occ_data = learned_prefs["occasion_insights"].get(occasion)
                if occ_data:
                    pref_colors = occ_data.get("preferred_colors", [])
                    if pref_colors:
                        lines.append(f"- For {occasion}, user prefers: {', '.join(pref_colors)}")
                    success_rate = occ_data.get("success_rate")
                    if success_rate is not None and success_rate < 0.5:
                        lines.append(
                            f"- Low success rate for {occasion} outfits — try different approaches"
                        )

        if worn_combinations and number_map:
            uuid_to_number = {uuid: num for num, uuid in number_map.items()}
            worn_sets = []
            for combo in worn_combinations:
                numbers = sorted([uuid_to_number[uuid] for uuid in combo if uuid in uuid_to_number])
                if numbers:
                    worn_sets.append("[" + ", ".join(map(str, numbers)) + "]")
            if worn_sets:
                lines.append(
                    f"- Recently worn or suggested outfits (prefer variety, do not repeat identical combinations): {', '.join(worn_sets)}"
                )

        if lines:
            return "\nUSER PREFERENCES:\n" + "\n".join(lines)
        return ""

    async def _get_learned_preferences(self, user_id: UUID, occasion: str | None = None) -> dict:
        result = await self.db.execute(
            select(UserLearningProfile).where(UserLearningProfile.user_id == user_id)
        )
        profile = result.scalar_one_or_none()

        if not profile or not profile.last_computed_at:
            return {}

        preferences = {}

        if profile.color_scores:
            liked_colors = sorted(
                [(c, s) for c, s in profile.color_scores.items() if s > 0.2],
                key=lambda x: x[1],
                reverse=True,
            )[:5]
            disliked_colors = sorted(
                [(c, s) for c, s in profile.color_scores.items() if s < -0.2],
                key=lambda x: x[1],
            )[:3]

            if liked_colors:
                preferences["learned_favorite_colors"] = [c for c, _ in liked_colors]
            if disliked_colors:
                preferences["learned_avoid_colors"] = [c for c, _ in disliked_colors]

        if profile.style_scores:
            liked_styles = sorted(
                [(s, score) for s, score in profile.style_scores.items() if score > 0.2],
                key=lambda x: x[1],
                reverse=True,
            )[:3]
            if liked_styles:
                preferences["learned_preferred_styles"] = [s for s, _ in liked_styles]

        if occasion:
            occ_data = profile.occasion_patterns.get(occasion)
            if occ_data:
                preferences["occasion_insights"] = {occasion: occ_data}

        return preferences

    async def _get_good_item_pairs(self, user_id: UUID) -> dict[UUID, list[UUID]]:
        result = await self.db.execute(
            select(ItemPairScore)
            .where(
                and_(
                    ItemPairScore.user_id == user_id,
                    ItemPairScore.compatibility_score > 0.3,
                    ItemPairScore.times_paired >= 2,
                )
            )
            .order_by(ItemPairScore.compatibility_score.desc())
            .limit(50)
        )
        pairs = list(result.scalars().all())

        good_pairs: dict[UUID, list[UUID]] = {}
        for pair in pairs:
            if pair.item1_id not in good_pairs:
                good_pairs[pair.item1_id] = []
            good_pairs[pair.item1_id].append(pair.item2_id)

            if pair.item2_id not in good_pairs:
                good_pairs[pair.item2_id] = []
            good_pairs[pair.item2_id].append(pair.item1_id)

        return good_pairs

    def _parse_ai_response(self, content: str) -> dict:
        def strip_comments(json_str: str) -> str:
            json_str = re.sub(r"//[^\n]*", "", json_str)
            json_str = re.sub(r"/\*[\s\S]*?\*/", "", json_str)
            return json_str

        try:
            return json.loads(content.strip())
        except json.JSONDecodeError:
            pass

        try:
            return json.loads(strip_comments(content.strip()))
        except json.JSONDecodeError:
            pass

        json_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", content)
        if json_match:
            extracted = json_match.group(1)
            try:
                return json.loads(extracted)
            except json.JSONDecodeError:
                pass
            try:
                return json.loads(strip_comments(extracted))
            except json.JSONDecodeError:
                pass

        start_idx = content.find("{")
        if start_idx != -1:
            brace_count = 0
            for i, char in enumerate(content[start_idx:], start_idx):
                if char == "{":
                    brace_count += 1
                elif char == "}":
                    brace_count -= 1
                    if brace_count == 0:
                        json_str = content[start_idx : i + 1]
                        try:
                            return json.loads(json_str)
                        except json.JSONDecodeError:
                            pass
                        try:
                            return json.loads(strip_comments(json_str))
                        except json.JSONDecodeError:
                            break

        start_idx = content.find("[")
        if start_idx != -1:
            bracket_count = 0
            for i, char in enumerate(content[start_idx:], start_idx):
                if char == "[":
                    bracket_count += 1
                elif char == "]":
                    bracket_count -= 1
                    if bracket_count == 0:
                        json_str = content[start_idx : i + 1]
                        try:
                            result = json.loads(json_str)
                            if isinstance(result, list) and len(result) > 0:
                                if isinstance(result[0], dict):
                                    return result[0]
                                return {"items": result}
                            return result
                        except json.JSONDecodeError:
                            break

        raise ValueError(f"Could not parse AI response as JSON: {content[:200]}")

    def _parse_multi_outfit_response(self, content: str) -> list[dict]:
        parsed = self._parse_ai_response(content)

        if isinstance(parsed, dict) and "outfits" in parsed:
            outfits = parsed["outfits"]
            if isinstance(outfits, list) and outfits:
                return outfits

        if isinstance(parsed, list) and parsed:
            return parsed

        if isinstance(parsed, dict) and "items" in parsed:
            return [parsed]

        return [parsed]

    async def _generate_parsed(
        self, ai_service: AIService, prompt: str, parse: Callable[[str], Any]
    ) -> tuple[TextGenerationResult, Any]:
        for attempt in range(1, PARSE_ATTEMPTS + 1):
            result = await ai_service.generate_text(prompt, return_metadata=True)
            try:
                return result, parse(result.content)
            except ValueError as e:
                # A second answer would hit the same token limit.
                if result.truncated or attempt == PARSE_ATTEMPTS:
                    raise
                logger.warning(f"AI answer was not valid JSON, asking again: {e}")
        raise AssertionError("unreachable")

    async def _save_outfit(
        self,
        outfit_data: dict,
        item_ids: list[UUID],
        item_type_map: dict[UUID, str],
        user: User,
        weather: WeatherData,
        occasion: str,
        source: OutfitSource,
        scheduled_date: date | None = None,
    ) -> Outfit:
        valid_ids = canonical_item_order(item_ids, item_type_map)
        reasoning = outfit_data.get("headline") or outfit_data.get("reasoning")
        style_notes = outfit_data.get("styling_tip") or outfit_data.get("style_notes")

        day = scheduled_date or get_user_today(user)
        outfit = Outfit(
            user_id=user.id,
            occasion=occasion,
            weather_data=weather.to_dict(),
            scheduled_for=day,
            seasons=[season_for_user(user, day)],
            reasoning=reasoning,
            style_notes=style_notes,
            ai_raw_response=outfit_data,
            source=source,
            status=OutfitStatus.pending,
        )

        self.db.add(outfit)
        await self.db.flush()

        layers = outfit_data.get("layers", {})
        for position, item_id in enumerate(valid_ids):
            layer_type = None
            for layer_name, layer_id in layers.items():
                if layer_id == str(item_id):
                    layer_type = layer_name
                    break

            outfit_item = OutfitItem(
                outfit_id=outfit.id,
                item_id=item_id,
                position=position,
                layer_type=layer_type,
            )
            self.db.add(outfit_item)

        await self.db.commit()
        await self.db.refresh(outfit)

        result = await self.db.execute(
            select(Outfit)
            .where(Outfit.id == outfit.id)
            .options(
                selectinload(Outfit.items).selectinload(OutfitItem.item),
                selectinload(Outfit.feedback),
                selectinload(Outfit.family_ratings).selectinload(FamilyOutfitRating.user),
            )
        )
        outfit = result.scalar_one()

        logger.info(f"Created outfit {outfit.id} with {len(valid_ids)} items")
        return outfit

    async def generate_recommendations(
        self,
        user: User,
        occasion: str,
        weather_override: WeatherData | None = None,
        exclude_items: list[UUID] | None = None,
        include_items: list[UUID] | None = None,
        source: OutfitSource = OutfitSource.on_demand,
        time_of_day: TimeOfDay | None = None,
        count: int = 1,
        single_outfit: bool = False,
        scheduled_date: date | None = None,
    ) -> list[Outfit]:
        # Guard first so deferral is unconditional, before any location/weather work.
        require_internal_ai("text")

        exclude_items = exclude_items or []
        include_items = include_items or []

        if not time_of_day:
            time_of_day = get_time_of_day(user)

        # Determine cache eligibility before auto-merge
        use_cache = not exclude_items and not single_outfit

        # Auto-exclude today's rejected items for this occasion
        rejected_ids = await self._get_today_rejected_item_ids(user, occasion)
        if rejected_ids:
            exclude_items = list(set(exclude_items) | rejected_ids)
            logger.info(f"Auto-excluding {len(rejected_ids)} rejected items for user {user.id}")

        if weather_override:
            weather = weather_override
        else:
            lat = float(user.location_lat) if user.location_lat is not None else None
            lon = float(user.location_lon) if user.location_lon is not None else None

            if (lat is None and lon is None) and user.location_name:
                try:
                    geocoded = await self.weather_service.geocode_location_name(user.location_name)
                except GeocodingServiceError as e:
                    logger.error(f"Geocoding failed for outfit generation: {e}")
                    raise CodedValueError(
                        "Could not resolve location. Please update your location in settings.",
                        code="LOCATION_UNRESOLVED",
                    ) from e
                if geocoded:
                    lat, lon, _ = geocoded

            if lat is None or lon is None:
                raise CodedValueError(
                    "User location not set. Please set location in settings.",
                    code="LOCATION_NOT_SET",
                )
            try:
                weather = await self.weather_service.get_current_weather(lat, lon)
            except WeatherServiceError as e:
                logger.error(f"Weather service failed: {e}")
                raise CodedValueError(
                    "Could not fetch weather data. Please try again or provide weather manually.",
                    code="WEATHER_UNAVAILABLE",
                ) from e

        preferences = user.preferences
        hot_day = stays_above_hot_threshold(weather, preferences)
        context = suggestion_context(
            weather,
            time_of_day,
            preferences,
            getattr(user, "body_measurements", None),
            user.locale,
        )

        ai_endpoints = None
        if preferences and preferences.ai_endpoints:
            ai_endpoints = preferences.ai_endpoints
        ai_service = AIService(endpoints=ai_endpoints)

        # Get candidate items (hard exclusions only)
        candidates = await self.get_candidate_items(
            user=user,
            weather=weather,
            occasion=occasion,
            preferences=preferences,
            exclude_items=exclude_items,
        )

        # Force-include specific items
        if include_items:
            include_set = set(include_items)
            existing_ids = {item.id for item in candidates}
            missing_ids = include_set - existing_ids

            if missing_ids:
                result = await self.db.execute(
                    select(ClothingItem).where(
                        and_(
                            ClothingItem.id.in_(missing_ids),
                            ClothingItem.user_id == user.id,
                            ClothingItem.status == ItemStatus.ready,
                            ClothingItem.is_archived.is_(False),
                        )
                    )
                )
                forced_items = list(result.scalars().all())
                candidates.extend(forced_items)
                logger.info(f"Force-included {len(forced_items)} items in recommendation")

            unresolved = include_set - {item.id for item in candidates}
            if unresolved:
                raise CodedValueError(
                    "One or more selected items could not be found or are not ready.",
                    code="ITEMS_NOT_FOUND",
                )

        if len(candidates) < 2:
            if await self._has_items_elsewhere(user):
                raise InsufficientWardrobeError(
                    "Not enough items at the current home. Move some items there or switch home.",
                    code="INSUFFICIENT_ITEMS_AT_HOME",
                )
            raise InsufficientWardrobeError(
                "Not enough items in wardrobe for recommendation. "
                "Please add more items or adjust filters."
            )

        mandatory_ids = set(include_items) if include_items else None
        item_type_map = {item.id: (item.type or "").lower() for item in candidates}
        if include_items:
            requested = deduplicate_by_body_slot(
                list(include_items), item_type_map, mandatory_item_ids=mandatory_ids
            )
            if not can_complete_outfit(requested, item_type_map):
                raise CodedValueError(
                    "The selected items cannot make a complete outfit with the rest of your "
                    "wardrobe.",
                    code="SELECTED_ITEMS_INCOMPLETE",
                )

        # Check cache for pre-generated suggestions (used when count is 1)
        if use_cache and count == 1:
            while True:
                cached = await pop_suggestion(user.id, occasion, include_items=include_items)
                if not cached:
                    break
                if not cached_suggestion_fits(cached.pop("_context", None), context, preferences):
                    logger.info(
                        "Cached suggestion was made for other weather or settings, skipping"
                    )
                    continue
                cached_number_map = cached.pop("_number_map", {})
                number_map = {int(k): UUID(v) for k, v in cached_number_map.items()}

                # Rejected items are covered too, because they were merged into exclude_items.
                if (
                    not set(picked_item_ids(cached.get("items"), number_map))
                    <= item_type_map.keys()
                ):
                    logger.info("Cached suggestion uses items no longer available, skipping")
                    continue

                item_ids = resolve_outfit_items(
                    cached, number_map, item_type_map, mandatory_ids, hot_day
                )
                if not has_wearable_piece(item_ids, item_type_map) or missing_regions(
                    item_ids, item_type_map
                ):
                    logger.info("Cached suggestion is empty or incomplete now, skipping")
                    continue
                logger.info(f"Using cached suggestion for user {user.id}, occasion: {occasion}")
                outfit = await self._save_outfit(
                    cached, item_ids, item_type_map, user, weather, occasion, source, scheduled_date
                )
                return [outfit]

        # Fetch scoring context
        recently_worn_dates = await self._get_recently_worn_dates(user)
        good_pairs = await self._get_good_item_pairs(user.id)
        learned_prefs = await self._get_learned_preferences(user.id, occasion=occasion)
        if learned_prefs:
            logger.info(
                f"Using learned preferences for user {user.id}: {list(learned_prefs.keys())}"
            )

        # Score items (replaces old filter approach)
        user_today = get_user_today(user)
        current_season = season_for_user(user, scheduled_date or user_today)
        scored = score_items(
            items=candidates,
            weather=weather,
            occasion=occasion,
            preferences=preferences,
            user_today=user_today,
            current_season=current_season,
            learned_prefs=learned_prefs,
            good_pairs=good_pairs,
            recently_worn_dates=recently_worn_dates,
            mandatory_item_ids=set(include_items) if include_items else None,
            rotation=Random(),
        )

        # Format enriched prompt
        items_text, number_map = self._format_items_for_prompt(scored, good_pairs, user_today)
        mandatory_items_section = self._format_mandatory_items_section(include_items, number_map)

        worn_combinations = await self._get_recently_worn_outfit_combinations(user, days=7)
        suggested_combinations = await self._get_recently_suggested_outfit_combinations(
            user, hours=12
        )
        avoid_combinations = worn_combinations | suggested_combinations

        preferences_text = self._format_preferences_for_prompt(
            preferences,
            learned_prefs,
            avoid_combinations,
            number_map,
            occasion=occasion,
            body_measurements=getattr(user, "body_measurements", None),
        )

        prompt = RECOMMENDATION_PROMPT.format(
            occasion=occasion,
            time_of_day=time_of_day,
            temperature=weather.temperature,
            feels_like=weather.feels_like,
            condition=weather.condition,
            precipitation_chance=weather.precipitation_chance,
            temp_range_text="\n".join(
                line
                for line in (
                    format_temp_range_text(weather),
                    format_outerwear_text(weather, preferences),
                )
                if line
            ),
            preferences_text=preferences_text,
            items_text=items_text,
            mandatory_items_section=mandatory_items_section,
        )

        # For single_outfit mode (notifications), replace multi-outfit format
        if single_outfit:
            prompt = re.sub(
                r"Respond with valid JSON containing exactly \d+.*$",
                SINGLE_OUTFIT_FORMAT,
                prompt,
                flags=re.DOTALL,
            )
        prompt = with_outfit_language(prompt, user.locale)

        logger.info(
            f"Generating recommendation for user {user.id}, "
            f"occasion: {occasion}, items: {len(scored)}"
        )

        try:
            result, parsed = await self._generate_parsed(
                ai_service,
                prompt,
                self._parse_ai_response if single_outfit else self._parse_multi_outfit_response,
            )
            logger.info(
                f"AI recommendation generated (model: {result.model}, endpoint: {result.endpoint})"
            )
            logger.debug(f"AI raw response: {result.content[:500]}")

            if single_outfit:
                outfit_data = parsed
                if isinstance(outfit_data, list) and len(outfit_data) > 0:
                    outfit_data = outfit_data[0]
                if not isinstance(outfit_data, dict):
                    raise ValueError(f"Expected dict, got {type(outfit_data)}")
                outfit_data["_ai_model"] = result.model
                outfit_data["_ai_endpoint"] = result.endpoint
                item_ids = resolve_outfit_items(
                    outfit_data, number_map, item_type_map, mandatory_ids, hot_day
                )
                # An answer with nothing usable fails rather than being built from scratch
                # under a headline the AI wrote for other pieces.
                if not has_wearable_piece(item_ids, item_type_map):
                    raise AIRecommendationError(
                        "AI did not select any valid items", code="RECOMMENDATION_EMPTY"
                    )
                if missing_regions(item_ids, item_type_map):
                    ranking = rank_by_fit(
                        candidates, weather, occasion, current_season, preferences, learned_prefs
                    )
                    completed = fill_best_partial([(outfit_data, item_ids)], ranking, item_type_map)
                    if completed is None:
                        raise AIRecommendationError(
                            INCOMPLETE_OUTFIT_ERROR, code="OUTFIT_INCOMPLETE"
                        )
                    outfit_data, item_ids = completed
                outfit = await self._save_outfit(
                    outfit_data,
                    item_ids,
                    item_type_map,
                    user,
                    weather,
                    occasion,
                    source,
                    scheduled_date,
                )
                return [outfit]

            # Multi-outfit parse
            outfit_list = parsed

            complete = []
            partials = []
            for od in outfit_list:
                od["_ai_model"] = result.model
                od["_ai_endpoint"] = result.endpoint
                item_ids = resolve_outfit_items(
                    od, number_map, item_type_map, mandatory_ids, hot_day
                )
                missing = missing_regions(item_ids, item_type_map)
                if not has_wearable_piece(item_ids, item_type_map):
                    logger.warning("AI outfit option has nothing left to wear, skipping")
                elif missing:
                    logger.warning(f"AI outfit option has no {', '.join(missing)} piece")
                    partials.append((od, item_ids))
                else:
                    complete.append((od, item_ids))

            # Items keep these in columns too, which older tags may lack.
            tags_by_id = {
                item.id: {
                    **(item.tags or {}),
                    "subtype": item.subtype,
                    "primary_color": item.primary_color,
                    "pattern": item.pattern,
                    "material": item.material,
                }
                for item in candidates
            }
            complete = order_options(complete, item_type_map, tags_by_id)

            chosen = complete[:count]
            # Filling in a piece the AI did not choose is a last resort, because the AI's
            # own complete options are better matched than anything added here.
            if not chosen and partials:
                ranking = rank_by_fit(
                    candidates, weather, occasion, current_season, preferences, learned_prefs
                )
                completed = fill_best_partial(partials, ranking, item_type_map)
                if completed is None:
                    raise AIRecommendationError(INCOMPLETE_OUTFIT_ERROR, code="OUTFIT_INCOMPLETE")
                chosen = [completed]
            if not chosen:
                raise AIRecommendationError(
                    "AI did not select any valid items", code="RECOMMENDATION_EMPTY"
                )

            outfits = [
                await self._save_outfit(
                    od, item_ids, item_type_map, user, weather, occasion, source, scheduled_date
                )
                for od, item_ids in chosen
            ]

            # Cache remaining complete outfits for "Try Another"
            leftovers = [od for od, _ in complete[count:]]
            if use_cache and leftovers:
                serializable_map = {str(k): str(v) for k, v in number_map.items()}
                to_cache = []
                for od in leftovers:
                    od["_number_map"] = serializable_map
                    od["_context"] = context
                    to_cache.append(od)
                await push_suggestions(user.id, occasion, to_cache, include_items=include_items)
                logger.info(f"Cached {len(to_cache)} additional suggestions for user {user.id}")

            return outfits

        except AIRecommendationError:
            raise
        except AIResponseTruncatedError as e:
            # Preserve the specific, actionable cause instead of the generic message
            # below — the AI endpoint responded successfully, it just didn't produce
            # any output content (see AIResponseTruncatedError for why).
            logger.error(f"AI recommendation failed: {e}")
            raise AIRecommendationError(
                str(e), code="AI_RESPONSE_EMPTY", max_tokens=e.max_tokens
            ) from e
        except Exception as e:
            logger.error(f"AI recommendation failed: {e}")
            raise AIRecommendationError(
                "AI service is not available. Please check your AI endpoint configuration in Settings."
            ) from e

    async def generate_recommendation(
        self,
        user: User,
        occasion: str,
        weather_override: WeatherData | None = None,
        exclude_items: list[UUID] | None = None,
        include_items: list[UUID] | None = None,
        source: OutfitSource = OutfitSource.on_demand,
        time_of_day: TimeOfDay | None = None,
        single_outfit: bool = False,
        scheduled_date: date | None = None,
    ) -> Outfit:
        outfits = await self.generate_recommendations(
            user=user,
            occasion=occasion,
            weather_override=weather_override,
            exclude_items=exclude_items,
            include_items=include_items,
            source=source,
            time_of_day=time_of_day,
            count=1,
            single_outfit=single_outfit,
            scheduled_date=scheduled_date,
        )
        return outfits[0]


class InsufficientWardrobeError(Coded, Exception):
    code = "INSUFFICIENT_WARDROBE"


class AIRecommendationError(Coded, Exception):
    code = "AI_SERVICE_UNAVAILABLE"
