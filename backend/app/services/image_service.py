import asyncio
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import TypeVar

import anyio
import imagehash
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from app.config import get_settings
from app.services import background_removal
from app.services.object_store import InvalidObjectKey, ObjectStore, get_object_store
from app.utils.errors import Coded, CodedValueError

PhotoResult = TypeVar("PhotoResult", bound=Mapping[str, str | None])

logger = logging.getLogger(__name__)

settings = get_settings()


@dataclass(frozen=True)
class ImageVariant:
    path_field: str
    suffix: str
    max_px: int
    quality: int

    @property
    def box(self) -> tuple[int, int]:
        return (self.max_px, self.max_px)


# Thumbnails are 400px so that ~200px cards stay sharp on retina screens.
VARIANTS = (
    ImageVariant("image_path", "", 2400, 95),
    ImageVariant("medium_path", "_medium", 800, 90),
    ImageVariant("thumbnail_path", "_thumb", 400, 88),
)
ORIGINAL = VARIANTS[0]
MEDIUM = VARIANTS[1]

# A split crop gets this much room around its box (of its longer side) so a box that clips a
# sleeve or a shoe still includes it.
SPLIT_CROP_PADDING = 0.02

IMAGE_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
ALLOWED_EXTENSIONS = frozenset(IMAGE_MIME_TYPES)
ALLOWED_MIME_TYPES = frozenset(IMAGE_MIME_TYPES.values())


def _flatten_to_rgb(image: Image.Image) -> Image.Image:
    if image.mode in ("RGBA", "P", "LA"):
        background = Image.new("RGB", image.size, (255, 255, 255))
        if image.mode == "P":
            image = image.convert("RGBA")
        background.paste(image, mask=image.split()[-1] if image.mode == "RGBA" else None)
        return background
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def _folder_of(image_path: str) -> str:
    return image_path.rsplit("/", 1)[0]


def _missing_image(image_path: str) -> CodedValueError:
    logger.error("Image not found: %s", image_path)
    return CodedValueError("Image not found", code="IMAGE_FILE_MISSING")


class ImageTooLargeError(Coded, ValueError):
    code = "IMAGE_TOO_MANY_PIXELS"

    def __init__(self, pixels: int, limit_pixels: int):
        self.pixels = pixels
        self.limit_pixels = limit_pixels
        megapixels = round(pixels / 1_000_000, 1)
        limit = round(limit_pixels / 1_000_000, 1)
        super().__init__(
            f"Image is {megapixels}MP, above the {limit}MP limit",
            megapixels=megapixels,
            limit=limit,
        )


class ImageService:
    def __init__(self, store: ObjectStore | None = None):
        self.store = store if store is not None else get_object_store()

    def _generate_filename(self, extension: str = ".jpg") -> str:
        """Generate a unique filename."""
        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        unique_id = uuid.uuid4().hex[:8]
        return f"{timestamp}_{unique_id}{extension}"

    def _convert_heic(self, image_data: bytes) -> Image.Image:
        """Convert HEIC/HEIF to PIL Image."""
        register_heif_opener()
        return Image.open(BytesIO(image_data))

    def _open_bounded(self, image_data: bytes, ext: str) -> Image.Image:
        """Open an upload without ever allocating a full-resolution buffer for it.

        Image.open parses only the header, and draft() picks a JPEG DCT scaling
        factor, so both run before any pixel decode. draft never scales below the
        requested box, so the variants generated afterwards are unaffected. It is
        a no-op for formats that cannot scale during decode, which is why the
        ceiling is checked on the post-draft size.
        """
        if ext in (".heic", ".heif"):
            image = self._convert_heic(image_data)
        else:
            image = Image.open(BytesIO(image_data))

        image.draft("RGB", ORIGINAL.box)

        pixels = image.size[0] * image.size[1]
        limit_pixels = int(settings.max_image_megapixels * 1_000_000)
        if pixels > limit_pixels:
            raise ImageTooLargeError(pixels, limit_pixels)

        return image

    def encode_variant(self, image: Image.Image, variant: ImageVariant) -> bytes:
        image = _flatten_to_rgb(image.copy())
        image.thumbnail(variant.box, Image.Resampling.LANCZOS)
        output = BytesIO()
        image.save(output, format="JPEG", quality=variant.quality, optimize=True)
        return output.getvalue()

    async def run_photo_write(self, write: Callable[[], PhotoResult]) -> PhotoResult:
        """Run a blocking write and discard its unpublished variants on cancellation."""
        task = asyncio.create_task(asyncio.to_thread(write))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Cancelling the waiter cannot stop the thread. Let it finish before
            # cleanup so a later write cannot recreate an object we just deleted.
            with anyio.CancelScope(shield=True):
                try:
                    paths = await task
                    # A background removal may also return the existing original
                    # as its backup. Only the freshly named variants belong to us.
                    await asyncio.to_thread(
                        self.delete_images,
                        {v.path_field: paths.get(v.path_field) for v in VARIANTS},
                    )
                except Exception:
                    logger.exception("Could not finish or discard a cancelled photo write")
            raise

    def small_copy(self, image_data: bytes, original_filename: str) -> bytes:
        """An upright, reduced JPEG of an upload, for a look at it before it is stored."""
        image = self._open_bounded(image_data, Path(original_filename).suffix.lower())
        return self.encode_variant(ImageOps.exif_transpose(image), MEDIUM)

    async def process_and_store(
        self, user_id: uuid.UUID, image_data: bytes, original_filename: str
    ) -> dict[str, str]:
        """
        Process an uploaded image and store all sizes.

        Returns the object key of each variant plus the pHash:
        {
            "image_path": "user_id/20240116_123456_abc123.jpg",
            "medium_path": "user_id/20240116_123456_abc123_medium.jpg",
            "thumbnail_path": "user_id/20240116_123456_abc123_thumb.jpg",
            "image_hash": "c3d4...",
        }
        """
        return await self.run_photo_write(
            lambda: self._process_and_store(user_id, image_data, original_filename)
        )

    def _process_and_store(
        self,
        user_id: uuid.UUID,
        image_data: bytes,
        original_filename: str,
    ) -> dict[str, str]:
        # Validate file extension
        ext = Path(original_filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise CodedValueError(f"Unsupported file type: {ext}", code="UNSUPPORTED_IMAGE_TYPE")

        image = self._open_bounded(image_data, ext)

        # iPhones (and some Android cameras) store a raw sensor image plus an EXIF
        # orientation tag instead of rotating pixels, so portrait photos must be
        # transposed here or they end up sideways in storage and in AI tagging.
        image = ImageOps.exif_transpose(image)

        image_hash = self._phash_of(image)
        paths: dict[str, str] = self._write_variants(image, str(user_id))
        paths["image_hash"] = image_hash
        return paths

    def crop_to_jpeg(
        self, image_path: str, left: float, top: float, width: float, height: float
    ) -> bytes:
        """Cut a box (fractions 0-1 of the stored photo) out of it as full-quality JPEG bytes.

        Stored photos are already upright, so a box drawn on one lines up with the pixels.
        """
        return self.crop_image(self._source(image_path), left, top, width, height)

    @staticmethod
    def crop_image(data: bytes, left: float, top: float, width: float, height: float) -> bytes:
        """Crop the supplied image at fractional coordinates and encode it as JPEG."""
        with Image.open(BytesIO(data)) as opened:
            image = _flatten_to_rgb(opened)
            full_w, full_h = image.size
            x0, y0 = left * full_w, top * full_h
            x1, y1 = x0 + width * full_w, y0 + height * full_h
            pad = SPLIT_CROP_PADDING * max(x1 - x0, y1 - y0)
            box = (
                max(int(x0 - pad), 0),
                max(int(y0 - pad), 0),
                min(int(x1 + pad) + 1, full_w),
                min(int(y1 + pad) + 1, full_h),
            )
            if box[2] - box[0] < 1 or box[3] - box[1] < 1:
                raise CodedValueError("The box is outside the photo", code="BOX_OUTSIDE_PHOTO")
            output = BytesIO()
            image.crop(box).save(output, format="JPEG", quality=VARIANTS[0].quality, optimize=True)
            return output.getvalue()

    def delete_superseded(
        self, old: Mapping[str, str | None], new: Mapping[str, str | None]
    ) -> None:
        """Delete the objects of the columns `new` rewrites that `new` no longer names.

        Columns `new` leaves out (a rotate keeps the backup) are untouched. Call it
        only after `new` is committed, so a failed commit never leaves a row
        pointing at a deleted object.
        """
        kept = {path for path in new.values() if path}
        self.delete_images({key: old[key] for key in new if key in old and old[key] not in kept})

    def delete_images(self, paths: Mapping[str, str | None]) -> None:
        """Delete all image objects named by the supplied photo fields."""
        for field, key in paths.items():
            if key and field != "image_hash":
                self.store.delete(key)

    def validate_image(self, image_data: bytes, content_type: str) -> bool:
        """Validate image data and content type."""
        # Check content type
        if content_type not in ALLOWED_MIME_TYPES:
            return False

        # Check file size (max 20MB)
        if len(image_data) > 20 * 1024 * 1024:
            return False

        # Try to open as image
        try:
            if content_type in ("image/heic", "image/heif"):
                self._convert_heic(image_data)
            else:
                Image.open(BytesIO(image_data))
            return True
        except Exception:
            return False

    def compute_phash(self, image_data: bytes, original_filename: str) -> str:
        """
        Compute perceptual hash (pHash) for an image.

        Returns a 16-character hex string representing the 64-bit hash.
        """
        image = self._open_bounded(image_data, Path(original_filename).suffix.lower())
        return self._phash_of(ImageOps.exif_transpose(image))

    def _phash_of(self, image: Image.Image) -> str:
        if image.mode != "RGB":
            image = image.convert("RGB")
        return str(imagehash.phash(image))

    @staticmethod
    def hash_distance(hash1: str, hash2: str) -> int:
        """
        Compute Hamming distance between two hashes.

        Lower distance = more similar images.
        Distance 0 = identical/near-identical images.
        Distance < 10 = very similar images.
        """
        h1 = imagehash.hex_to_hash(hash1)
        h2 = imagehash.hex_to_hash(hash2)
        return h1 - h2

    @staticmethod
    def is_duplicate(hash1: str, hash2: str, threshold: int = 8) -> bool:
        """
        Check if two images are duplicates based on hash distance.

        Default threshold of 8 catches near-identical images while allowing
        for minor differences in lighting/compression.
        """
        return ImageService.hash_distance(hash1, hash2) <= threshold

    def _write_variants(self, image: Image.Image, folder: str) -> dict[str, str]:
        # Every rewrite gets a fresh base name, because clients cache images by URL.
        base_name = self._generate_filename(".jpg").rsplit(".", 1)[0]
        paths = {}
        try:
            for variant in VARIANTS:
                path = f"{folder}/{base_name}{variant.suffix}.jpg"
                data = self.encode_variant(image, variant)
                paths[variant.path_field] = path
                self.store.write(path, data)
        except Exception:
            for key in paths.values():
                try:
                    self.store.delete(key)
                except (OSError, InvalidObjectKey):
                    logger.exception("Could not discard unpublished image %s", key)
            raise
        return paths

    def _source(self, image_path: str) -> bytes:
        try:
            return self.store.read(image_path)
        except FileNotFoundError as e:
            raise _missing_image(image_path) from e

    def regenerate_variants(self, image_path: str) -> None:
        """Regenerate an item's medium and thumbnail objects under their existing names."""
        folder, filename = image_path.rsplit("/", 1)
        base_name = filename.rsplit(".", 1)[0].replace("_medium", "").replace("_thumb", "")
        with Image.open(BytesIO(self.store.read(image_path))) as image:
            for variant in VARIANTS[1:]:
                key = f"{folder}/{base_name}{variant.suffix}.jpg"
                self.store.write(key, self.encode_variant(image, variant))

    def remove_background(
        self,
        image_path: str,
        backup_path: str | None = None,
        bg_color: tuple[int, int, int] = (255, 255, 255),
    ) -> dict[str, str]:
        """Write the cut-out photo under new names and return its columns.

        The first removal keeps the untouched photo as the backup, so a later
        removal never replaces the true original with a processed one.
        """
        with Image.open(BytesIO(self._source(image_path))) as opened:
            image = opened.convert("RGB")
        result = background_removal.get_provider().remove(image)

        background = Image.new("RGBA", result.size, (*bg_color, 255))
        background.paste(result, mask=result.split()[3])

        paths = self._write_variants(background.convert("RGB"), _folder_of(image_path))
        paths["original_image_path"] = backup_path or image_path
        return paths

    def restore_original(self, backup_path: str) -> dict[str, str]:
        try:
            data = self.store.read(backup_path)
        except FileNotFoundError as e:
            raise CodedValueError(
                f"Backup not found: {backup_path}", code="ORIGINAL_IMAGE_MISSING"
            ) from e
        with Image.open(BytesIO(data)) as opened:
            image = opened.convert("RGB")
        return self._write_variants(image, _folder_of(backup_path))

    def rotate_image(self, image_path: str, direction: str = "cw") -> dict[str, str]:
        """Rotate 90 degrees ("cw" or "ccw") and write every size under new names."""
        angle = -90 if direction == "cw" else 90
        with Image.open(BytesIO(self._source(image_path))) as opened:
            image = _flatten_to_rgb(opened)
            image.load()
        return self._write_variants(image.rotate(angle, expand=True), _folder_of(image_path))
