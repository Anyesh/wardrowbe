import math


# JSON allows integers of any size (jsonb even rewrites 1e400 as a 401-digit integer), and one
# that does not fit in a float would fail every float field and arithmetic it reaches.
def is_finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


BODY_MEASUREMENT_NUMBERS = frozenset({"chest", "waist", "hips", "inseam", "height", "weight"})


def invalid_body_measurement(measurements: dict) -> str | None:
    """The first numeric measurement that is not a positive number, which AI prompts rely on."""
    for key, value in measurements.items():
        if key not in BODY_MEASUREMENT_NUMBERS or value is None:
            continue
        if not is_finite_number(value) or value <= 0:
            return key
    return None
