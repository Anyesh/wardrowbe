from typing import Annotated

from pydantic import AfterValidator

from app.utils.garment_vocabulary import canonical_colors, canonical_primary_color

# Matches the primary_color column, so any name a client may send can be stored as the primary.
COLOR_NAME_MAX_LENGTH = 50


def _check_length(name: str) -> None:
    if len(name) > COLOR_NAME_MAX_LENGTH:
        raise ValueError(f"Colour names are at most {COLOR_NAME_MAX_LENGTH} characters")


def _primary_color(name: str) -> str | None:
    canonical = canonical_primary_color(name)
    if canonical is not None:
        _check_length(canonical)
    return canonical


def _colors(names: list[str]) -> list[str]:
    canonical = canonical_colors(names)
    for name in canonical:
        _check_length(name)
    return canonical


# A blank name clears the colour rather than storing an empty string no swatch or filter can use.
ColorName = Annotated[str, AfterValidator(_primary_color)]
ColorList = Annotated[list[str], AfterValidator(_colors)]
