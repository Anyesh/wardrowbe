from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from app.schemas.color import ColorList
from app.utils.garment_vocabulary import OCCASIONS, SEASONS
from app.utils.preference_defaults import DEFAULT_OCCASION

MAX_AUTHORING_TEXT_LENGTH = 2000
VALID_OCCASIONS = frozenset(OCCASIONS)


def _normalize_occasion(value: str) -> str:
    occasion = value.strip().lower()
    if occasion not in VALID_OCCASIONS:
        raise ValueError(
            f"Invalid occasion '{occasion}'. Must be one of: {', '.join(sorted(VALID_OCCASIONS))}"
        )
    return occasion


Occasion = Annotated[str, Field(max_length=50), AfterValidator(_normalize_occasion)]

ALL_SEASON = "all-season"
VALID_SEASONS = frozenset(SEASONS)
_EACH_SEASON = VALID_SEASONS - {ALL_SEASON}
_SEASON_ALIASES = {"autumn": "fall"}
MAX_SEASONS = len(SEASONS)


def normalize_season(value: str) -> str:
    season = value.strip().lower()
    season = _SEASON_ALIASES.get(season, season)
    if season not in VALID_SEASONS:
        raise ValueError(f"Invalid season '{season}'. Must be one of: {', '.join(SEASONS)}")
    return season


def normalize_seasons(values: list[str]) -> list[str]:
    chosen = {normalize_season(value) for value in values}
    if ALL_SEASON in chosen or chosen >= _EACH_SEASON:
        return [ALL_SEASON]
    return [season for season in SEASONS if season in chosen]


Season = Annotated[str, Field(max_length=20), AfterValidator(normalize_season)]
Seasons = Annotated[list[str], Field(max_length=MAX_SEASONS), AfterValidator(normalize_seasons)]


# Default occasions saved before they were validated can hold any string, and reading them back
# must not fail, so an unlisted one reads as the default.
def stored_occasion_or_default(value: str | None) -> str:
    try:
        return _normalize_occasion(value) if value else DEFAULT_OCCASION
    except ValueError:
        return DEFAULT_OCCASION


class OutfitAttributeFields(BaseModel):
    """Optional descriptive outfit attributes shared by the authoring and studio
    request schemas. seasons uses the item season vocabulary (spring, summer, fall,
    winter, all-season); formality is free-form but canonically very-casual through
    very-formal. season is the single free-form season clients sent before seasons
    existed; it is read only when seasons is left out.
    """

    seasons: Seasons | None = None
    season: Annotated[str | None, Field(max_length=20)] = None
    formality: Annotated[str | None, Field(max_length=50)] = None
    palette: ColorList | None = Field(
        default=None,
        max_length=10,
        description="Dominant outfit colors, most prominent first",
    )
    notes: Annotated[str | None, Field(max_length=MAX_AUTHORING_TEXT_LENGTH)] = None

    @field_validator("season", "formality")
    @classmethod
    def normalize_label(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return v.strip().lower() or None

    def resolved_seasons(self) -> list[str] | None:
        if self.seasons is not None:
            return self.seasons
        if self.season is None:
            return None
        try:
            return normalize_seasons([self.season])
        except ValueError:
            # Free-form seasons were accepted before the vocabulary applied; keep them.
            return [self.season]

    @field_validator("palette", mode="before")
    @classmethod
    def validate_palette_lengths(cls, v: object) -> object:
        if isinstance(v, list) and any(
            isinstance(c, str) and not 1 <= len(c.strip()) <= 50 for c in v
        ):
            raise ValueError("Palette colors must be 1-50 characters")
        return v

    @field_validator("palette")
    @classmethod
    def collapse_empty_palette(cls, v: list[str] | None) -> list[str] | None:
        # [] collapses to None so "no palette" has a single representation
        return v or None


class BoardPlacement(BaseModel):
    """Where an item sits on the Studio board, independent of the board's size.

    cx and cy are the item's centre as fractions of the board width and height, w is its
    width as a fraction of the board width and z its stacking order, 0 at the back.
    """

    model_config = ConfigDict(extra="forbid")

    cx: float = Field(ge=0, le=1)
    cy: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    z: int = Field(ge=0, le=100)


BoardLayout = Annotated[dict[UUID, BoardPlacement], Field(max_length=20)]
