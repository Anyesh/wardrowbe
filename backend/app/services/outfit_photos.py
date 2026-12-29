from collections.abc import Iterable
from typing import Literal

from app.models.outfit import Outfit
from app.services.image_service import ImageService

# An outfit's photos: "look" is the look laid out, "worn" one taken wearing it.
PhotoKind = Literal["look", "worn"]
PHOTO_PREFIX: dict[str, str] = {"look": "photo", "worn": "worn_photo"}
PHOTO_SIZES = {
    "image_path": "_path",
    "medium_path": "_medium_path",
    "thumbnail_path": "_thumbnail_path",
}

PhotoPaths = dict[str, str | None]


def photo_paths(outfit: Outfit, kind: PhotoKind) -> PhotoPaths:
    """The files of one of an outfit's photos, in the shape ImageService.delete_images takes."""
    prefix = PHOTO_PREFIX[kind]
    return {size: getattr(outfit, prefix + suffix) for size, suffix in PHOTO_SIZES.items()}


def all_photo_paths(outfit: Outfit) -> list[PhotoPaths]:
    return [photo_paths(outfit, kind) for kind in PHOTO_PREFIX]


def delete_photo_files(photos: Iterable[PhotoPaths]) -> None:
    """Call only once the outfits are gone, so a failed commit never leaves one without its photos."""
    image_service = ImageService()
    for photo in photos:
        image_service.delete_images(photo)
