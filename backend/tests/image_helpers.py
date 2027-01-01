from pathlib import Path

from app.config import get_settings


def stored_image_file(key: str = "") -> Path:
    """Inspect the filesystem backend directly without exposing its paths to app code."""
    return Path(get_settings().storage_path) / key
