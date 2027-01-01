from dataclasses import dataclass
from datetime import date
from math import prod
from random import Random
from statistics import median
from uuid import UUID

from app.models.item import ClothingItem
from app.models.preference import UserPreference
from app.models.user import User
from app.services.weather_service import WeatherData
from app.utils.clothing import ITEM_ROLE
from app.utils.garment_vocabulary import FABRIC_TYPES, FORMALITY, OCCASION_FORMALITY
from app.utils.preference_defaults import DEFAULT_PREFER_UNDERUSED_ITEMS
from app.utils.scales import (
    DEFAULT_AVOID_REPEAT_DAYS,
    DEFAULT_COLD_THRESHOLD,
    DEFAULT_HOT_THRESHOLD,
)

_NORTH_SEASON = {
    1: "winter",
    2: "winter",
    3: "spring",
    4: "spring",
    5: "spring",
    6: "summer",
    7: "summer",
    8: "summer",
    9: "fall",
    10: "fall",
    11: "fall",
    12: "winter",
}

_SOUTH_SEASON = {
    1: "summer",
    2: "summer",
    3: "fall",
    4: "fall",
    5: "fall",
    6: "winter",
    7: "winter",
    8: "winter",
    9: "spring",
    10: "spring",
    11: "spring",
    12: "summer",
}


def get_season(month: int, latitude: float | None = None) -> str:
    if latitude is not None and latitude < 0:
        return _SOUTH_SEASON[month]
    return _NORTH_SEASON[month]


def season_for_user(user: User, day: date) -> str:
    lat = float(user.location_lat) if user.location_lat is not None else None
    return get_season(day.month, lat)


FORMALITY_ORDER = list(FORMALITY)

SEASON_ADJACENCY = {
    "spring": ["summer", "winter"],
    "summer": ["spring", "fall"],
    "fall": ["summer", "winter"],
    "winter": ["fall", "spring"],
}

TOP_N = 70
MIN_ITEMS_FOR_SCORING = 50

SENSITIVITY_SHIFT = 5

# The fewest candidates the prompt keeps for each role, even when the whole category scores below
# the TOP_N cut. In mild weather most items tie, so without these the cut falls at random and one
# category (shirts, say) can crowd out the layers and shoes that would make the looks differ.
MIN_CANDIDATES_PER_ROLE = {
    "footwear": 8,
    "bottom": 14,
    "base_top": 16,
    "mid_layer": 6,
    "outer_layer": 7,
    "full_body": 6,
    "suit": 2,
}
LAYERS_OUT_OF_PLACE_WHEN_HOT = ("mid_layer", "outer_layer")
# Bags and hats finish a look rather than make one, so a few are enough.
MAX_ACCESSORIES = 4
# The prompt rules a backpack out for these, yet the model adds one when it is the only bag it sees.
NO_BACKPACK_OCCASIONS = {"date", "dinner", "formal", "party", "wedding"}
# Items this close in score suit the day equally well, so their order is drawn anew each time.
ROTATION_SPREAD = 0.15

TEMP_RANGE_MIN_SWING = 8.0
REMOVABLE_LAYER_HOT_FLOOR = 0.6

REMOVABLE_LAYER_TYPES = {"jacket", "coat", "blazer", "hoodie", "cardigan", "vest"}
RAIN_LAYER_TYPES = {"jacket", "coat", "hoodie", "poncho"}
RAIN_LIKELY_CHANCE = 50
WARM_LAYER_TYPES = REMOVABLE_LAYER_TYPES | {"sweater", "sweatshirt"}
COLD_EXPOSED_TYPES = {"shorts", "tank-top", "sandals", "camisole"}
HOT_PENALTY_TYPES = WARM_LAYER_TYPES | {"boots"}
HEAVY_LAYER_TYPES = {"coat"}
BARE_SLEEVES = {"short", "sleeveless"}
HEAVY_LAYER_MATERIALS = {"wool", "fleece", "down", "shearling", "tweed", "corduroy"}
WARM_MATERIALS = {
    "wool", "fleece", "corduroy", "flannel", "tweed", "cashmere", "mohair", "velvet",
    "shearling", "down", "wool-blend",
}  # fmt: skip
# Knit says how a fabric is made, not of what: it can be a winter jumper or a summer polo. So its
# weight decides which fabric it is scored like; a medium or unknown one is neither warm nor cool.
KNIT_SCORED_LIKE = {"heavy": "wool", "light": "cotton"}
COOL_MATERIALS = {
    "cotton", "linen", "silk", "poplin", "chambray", "viscose", "tropical-wool", "jersey", "pique",
}  # fmt: skip
HEAVY_LAYER_SUBTYPES = {
    "puffer",
    "parka",
    "peacoat",
    "overcoat",
    "duffle",
    "fur",
    "shearling",
    "down",
}


@dataclass
class ScoredItem:
    item: ClothingItem
    score: float = 1.0
    weather_score: float = 1.0
    formality_score: float = 1.0
    season_score: float = 1.0
    recency_score: float = 1.0
    preference_score: float = 1.0
    usage_score: float = 1.0
    pair_bonus: float = 0.0


def _temp_band(temp: float, cold_threshold: float, hot_threshold: float) -> str:
    if temp < cold_threshold:
        return "cold"
    if temp > hot_threshold:
        return "hot"
    return "mild"


def _temp_bucket_score(
    item_type: str,
    subtype: str,
    material: str,
    seasons: list[str],
    temp: float,
    cold_threshold: float,
    hot_threshold: float,
) -> float:
    # Sheer and thermal tights serve different weather needs, so the type alone
    # must not mark every pair as a warm layer. The materials match the cold-weather
    # rule below so the heat penalty hits the same pairs the cold reward favours.
    warm_fabric = material in WARM_MATERIALS or material == "knit"
    warm_tights = item_type == "tights" and (subtype == "thermal" or warm_fabric)
    band = _temp_band(temp, cold_threshold, hot_threshold)
    if band == "cold":
        if warm_tights or item_type in WARM_LAYER_TYPES or warm_fabric:
            return 1.0
        elif "winter" in seasons:
            return 1.0
        elif item_type in COLD_EXPOSED_TYPES:
            return 0.05
        else:
            return 0.7
    elif band == "hot":
        if warm_tights:
            return 0.05
        if material in COOL_MATERIALS or "summer" in seasons:
            return 1.0
        elif item_type in HOT_PENALTY_TYPES:
            return 0.05
        else:
            return 0.8
    else:
        return 1.0


def _fabric_factor(item: ClothingItem, band: str) -> float:
    """How far the fabric's weight and the sleeves rule the item out for this temperature."""
    tags = item.tags or {}
    weight, sleeve = tags.get("weight"), tags.get("sleeve")
    if band == "cold":
        return (0.5 if weight == "light" else 1.0) * (0.5 if sleeve in BARE_SLEEVES else 1.0)
    if band == "hot":
        return 0.3 if weight == "heavy" else 1.0
    return 1.0


def _is_heavy_layer(item_type: str, material: str, subtype: str) -> bool:
    return (
        item_type in HEAVY_LAYER_TYPES
        or material in HEAVY_LAYER_MATERIALS
        or subtype in HEAVY_LAYER_SUBTYPES
    )


def scoring_temp_range(weather: WeatherData) -> tuple[float, float] | None:
    if weather.window_min is None or weather.window_max is None:
        return None
    if (weather.window_max - weather.window_min) < TEMP_RANGE_MIN_SWING:
        return None
    return weather.window_min, weather.window_max


def _resolve_temp_thresholds(preferences: UserPreference | None) -> tuple[float, float]:
    cold_threshold = DEFAULT_COLD_THRESHOLD
    hot_threshold = DEFAULT_HOT_THRESHOLD

    if preferences:
        if preferences.cold_threshold is not None:
            cold_threshold = preferences.cold_threshold
        if preferences.hot_threshold is not None:
            hot_threshold = preferences.hot_threshold
        if preferences.temperature_sensitivity == "high":
            cold_threshold += SENSITIVITY_SHIFT
            hot_threshold -= SENSITIVITY_SHIFT
        elif preferences.temperature_sensitivity == "low":
            cold_threshold -= SENSITIVITY_SHIFT
            hot_threshold += SENSITIVITY_SHIFT

    return cold_threshold, hot_threshold


def stays_above_hot_threshold(weather: WeatherData, preferences: UserPreference | None) -> bool:
    # The raw window, not scoring_temp_range: that hides swings under 8C, which would
    # let a hot midday reading stand in for a cool evening.
    _, hot_threshold = _resolve_temp_thresholds(preferences)
    coolest = weather.window_min if weather.window_min is not None else weather.temperature
    return coolest > hot_threshold


def temperature_band(temp: float, preferences: UserPreference | None) -> str:
    return _temp_band(temp, *_resolve_temp_thresholds(preferences))


def rain_likely(weather: WeatherData) -> bool:
    return weather.precipitation_chance > RAIN_LIKELY_CHANCE


def _weather_score(
    item: ClothingItem,
    weather: WeatherData,
    preferences: UserPreference | None,
) -> float:
    cold_threshold, hot_threshold = _resolve_temp_thresholds(preferences)

    item_type = (item.type or "").lower()
    material = (item.material or "").lower()
    subtype = (item.subtype or "").lower()
    seasons = item.season or []
    if material == "knit" and item_type in FABRIC_TYPES:
        material = KNIT_SCORED_LIKE.get((item.tags or {}).get("weight"), "")

    temp_range = scoring_temp_range(weather)

    if temp_range is not None:
        low = _temp_bucket_score(
            item_type, subtype, material, seasons, temp_range[0], cold_threshold, hot_threshold
        )
        high = _temp_bucket_score(
            item_type, subtype, material, seasons, temp_range[1], cold_threshold, hot_threshold
        )
        if item_type in REMOVABLE_LAYER_TYPES and not _is_heavy_layer(item_type, material, subtype):
            high = max(high, REMOVABLE_LAYER_HOT_FLOOR)
        score = (
            low * _fabric_factor(item, _temp_band(temp_range[0], cold_threshold, hot_threshold))
            + high * _fabric_factor(item, _temp_band(temp_range[1], cold_threshold, hot_threshold))
        ) / 2
    else:
        score = _temp_bucket_score(
            item_type,
            subtype,
            material,
            seasons,
            weather.temperature,
            cold_threshold,
            hot_threshold,
        ) * _fabric_factor(item, temperature_band(weather.temperature, preferences))

    if rain_likely(weather) and item_type in RAIN_LAYER_TYPES:
        score = min(1.0, score + 0.1)

    return score


def _formality_score(item: ClothingItem, occasion: str) -> float:
    item_formality = (item.formality or "casual").lower()
    allowed = OCCASION_FORMALITY.get(occasion.lower(), ("casual", "smart-casual"))

    if item_formality in allowed:
        return 1.0

    if item_formality not in FORMALITY_ORDER:
        return 0.5

    item_idx = FORMALITY_ORDER.index(item_formality)
    min_distance = min(
        (abs(item_idx - FORMALITY_ORDER.index(a)) for a in allowed if a in FORMALITY_ORDER),
        default=2,
    )

    if min_distance == 1:
        return 0.5
    return 0.15


def _fit_factors(
    item: ClothingItem,
    weather: WeatherData,
    occasion: str,
    current_season: str,
    preferences: UserPreference | None,
    learned_prefs: dict | None,
) -> tuple[float, float, float, float]:
    return (
        _weather_score(item, weather, preferences),
        _formality_score(item, occasion),
        _season_score(item, current_season, weather, preferences),
        _preference_score(item, preferences, learned_prefs),
    )


def rank_by_fit(
    items: list[ClothingItem],
    weather: WeatherData,
    occasion: str,
    current_season: str,
    preferences: UserPreference | None,
    learned_prefs: dict | None,
) -> list[UUID]:
    # score_items leaves small wardrobes unscored, so filling a missing piece needs its own
    # ranking or it would fall back to database order. Most items tie on fit in mild
    # weather, so the least recently worn goes first to avoid adding the same piece every time.
    def key(item: ClothingItem) -> tuple[float, date]:
        fit = prod(
            _fit_factors(item, weather, occasion, current_season, preferences, learned_prefs)
        )
        return -fit, item.last_worn_at or date.min

    return [item.id for item in sorted(items, key=key)]


def _season_score(
    item: ClothingItem,
    current_season: str,
    weather: WeatherData | None = None,
    preferences: UserPreference | None = None,
) -> float:
    seasons = item.season or []
    if not seasons or "all-season" in seasons or current_season in seasons:
        return 1.0

    if weather is not None:
        cold_threshold, hot_threshold = _resolve_temp_thresholds(preferences)

        if weather.temperature >= hot_threshold and "summer" in seasons:
            return 1.0
        if weather.temperature <= cold_threshold and "winter" in seasons:
            return 1.0

    adjacent = SEASON_ADJACENCY.get(current_season, [])
    if any(s in adjacent for s in seasons):
        return 0.6

    return 0.2


def _recency_score(
    item: ClothingItem,
    user_today: date,
    avoid_days: int,
    worn_dates: dict[UUID, date],
) -> float:
    last_worn = worn_dates.get(item.id)
    if last_worn is None:
        return 1.0

    days_since = (user_today - last_worn).days
    if days_since <= 0:
        return 0.1
    if avoid_days <= 0:
        return 1.0

    return min(1.0, 0.1 + 0.9 * (days_since / avoid_days))


def _preference_score(
    item: ClothingItem,
    preferences: UserPreference | None,
    learned: dict | None,
) -> float:
    score = 1.0
    # Every colour on the item counts, not just the primary: a navy jumper with white
    # stripes should react to "avoid white" and to "love navy" alike.
    colors = {c.lower() for c in [item.primary_color, *(item.colors or [])] if c}

    if preferences:
        fav_colors = {c.lower() for c in (preferences.color_favorites or [])}
        avoid_colors = {c.lower() for c in (preferences.color_avoid or [])}

        if colors & fav_colors:
            score += 0.1
        if colors & avoid_colors:
            score -= 0.3

    if learned:
        learned_favs = {c.lower() for c in learned.get("learned_favorite_colors", [])}
        learned_avoids = {c.lower() for c in learned.get("learned_avoid_colors", [])}

        if colors & learned_favs:
            score += 0.05
        if colors & learned_avoids:
            score -= 0.15

        learned_styles = [s.lower() for s in learned.get("learned_preferred_styles", [])]
        item_styles = [s.lower() for s in (item.style or [])]
        style_bonus = sum(0.03 for s in item_styles if s in learned_styles)
        score += min(0.1, style_bonus)

    return max(0.3, min(1.2, score))


def _usage_score(item: ClothingItem, median_wear: float) -> float:
    wear_count = item.wear_count or 0
    if median_wear <= 1:
        return 1.0
    ratio = wear_count / median_wear
    if ratio <= 0.3:
        return 1.15
    elif ratio <= 0.7:
        return 1.05
    elif ratio <= 1.5:
        return 1.0
    else:
        return 0.9


def _sort_mandatory_first(
    scored: list[ScoredItem],
    mandatory_item_ids: set[UUID] | None,
) -> list[ScoredItem]:
    if not mandatory_item_ids:
        return scored

    return sorted(scored, key=lambda s: s.item.id not in mandatory_item_ids)


def _role_of(scored_item: ScoredItem) -> str | None:
    return ITEM_ROLE.get((scored_item.item.type or "").lower())


def _ensure_role_diversity(
    scored: list[ScoredItem],
    top_n: int = TOP_N,
    mandatory_item_ids: set[UUID] | None = None,
    hot_day: bool = False,
) -> list[ScoredItem]:
    if len(scored) <= top_n:
        return scored

    mandatory = mandatory_item_ids or set()
    keep = [s for s in scored if s.item.id in mandatory]
    for role, minimum in MIN_CANDIDATES_PER_ROLE.items():
        if hot_day and role in LAYERS_OUT_OF_PLACE_WHEN_HOT:
            continue
        keep += [s for s in scored if _role_of(s) == role and s.item.id not in mandatory][:minimum]
    keep_ids = {s.item.id for s in keep}
    # scored is already score-ordered, so taking the front of it drops the weakest entries.
    room = max(top_n - len(keep), 0)
    filler = [s for s in scored if s.item.id not in keep_ids][:room]

    new_head = keep + filler
    new_head.sort(key=lambda s: (s.item.id in mandatory, s.score), reverse=True)
    new_head_ids = {s.item.id for s in new_head}
    return new_head + [s for s in scored if s.item.id not in new_head_ids]


def _without_unfit_bags(
    scored: list[ScoredItem], occasion: str, mandatory_item_ids: set[UUID] | None
) -> list[ScoredItem]:
    if occasion not in NO_BACKPACK_OCCASIONS:
        return scored
    mandatory = mandatory_item_ids or set()
    return [
        s
        for s in scored
        if s.item.id in mandatory or (s.item.subtype or "").strip().lower() != "backpack"
    ]


def _split_accessories(
    scored: list[ScoredItem], mandatory_item_ids: set[UUID] | None
) -> tuple[list[ScoredItem], list[ScoredItem]]:
    """The garments, and apart from them the best few accessories.

    Weather and formality barely touch a bag, so it would otherwise top the list, and the prompt
    tells the model to prefer what is near the top.
    """
    mandatory = mandatory_item_ids or set()
    accessories = [s for s in scored if _role_of(s) == "accessory" and s.item.id not in mandatory]
    ids = {s.item.id for s in accessories}
    garments = [s for s in scored if s.item.id not in ids]
    return garments, accessories[:MAX_ACCESSORIES]


def _pair_bonus(
    item: ClothingItem,
    top_items: list[ClothingItem],
    good_pairs: dict[UUID, list[UUID]],
) -> float:
    if not good_pairs:
        return 0.0

    partners = good_pairs.get(item.id, [])
    if not partners:
        return 0.0

    top_ids = {i.id for i in top_items}
    count = sum(1 for p in partners if p in top_ids)
    return min(0.15, count * 0.05)


def score_items(
    items: list[ClothingItem],
    weather: WeatherData,
    occasion: str,
    preferences: UserPreference | None,
    user_today: date,
    current_season: str,
    learned_prefs: dict | None,
    good_pairs: dict[UUID, list[UUID]],
    recently_worn_dates: dict[UUID, date],
    mandatory_item_ids: set[UUID] | None = None,
    rotation: Random | None = None,
) -> list[ScoredItem]:
    if len(items) < MIN_ITEMS_FOR_SCORING:
        scored = [ScoredItem(item=item) for item in items]
        scored = _without_unfit_bags(scored, occasion, mandatory_item_ids)
        return _sort_mandatory_first(scored, mandatory_item_ids)

    avoid_days = DEFAULT_AVOID_REPEAT_DAYS
    if preferences and preferences.avoid_repeat_days is not None:
        avoid_days = preferences.avoid_repeat_days

    if preferences and preferences.variety_level:
        if preferences.variety_level == "high":
            avoid_days = max(avoid_days, int(avoid_days * 1.5))
        elif preferences.variety_level == "low":
            avoid_days = max(1, int(avoid_days * 0.5))

    use_underused = (
        preferences.prefer_underused_items if preferences else DEFAULT_PREFER_UNDERUSED_ITEMS
    )
    median_wear = median([i.wear_count or 0 for i in items]) if use_underused and items else 0

    scored = []
    for item in items:
        ws, fs, ss, ps = _fit_factors(
            item, weather, occasion, current_season, preferences, learned_prefs
        )
        rs = _recency_score(item, user_today, avoid_days, recently_worn_dates)
        us = _usage_score(item, median_wear) if use_underused else 1.0

        total = ws * fs * ss * rs * ps * us
        if rotation:
            total *= 1 + rotation.uniform(-ROTATION_SPREAD, ROTATION_SPREAD)

        scored.append(
            ScoredItem(
                item=item,
                score=total,
                weather_score=ws,
                formality_score=fs,
                season_score=ss,
                recency_score=rs,
                preference_score=ps,
                usage_score=us,
            )
        )

    scored.sort(key=lambda s: s.score, reverse=True)

    # Compute pair bonus for top 20 only
    top_20_items = [s.item for s in scored[:20]]
    for si in scored[:20]:
        si.pair_bonus = _pair_bonus(si.item, top_20_items, good_pairs)
        si.score += si.pair_bonus

    scored.sort(key=lambda s: s.score, reverse=True)
    scored = _sort_mandatory_first(scored, mandatory_item_ids)
    scored = _without_unfit_bags(scored, occasion, mandatory_item_ids)
    garments, accessories = _split_accessories(scored, mandatory_item_ids)
    # The accessories' places are set aside first, or a large wardrobe would leave them none.
    room = TOP_N - len(accessories)
    garments = _ensure_role_diversity(
        garments,
        room,
        mandatory_item_ids=mandatory_item_ids,
        hot_day=stays_above_hot_threshold(weather, preferences),
    )
    return garments[:room] + accessories
