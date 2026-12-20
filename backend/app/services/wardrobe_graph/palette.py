"""Paleta dominante de uma peça a partir da foto, com plano B pelo vocabulário de cores."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PIL import Image, ImageFilter

from app.services.wardrobe_graph.color_math import (
    Color,
    delta_e_2000,
)

WORK_SIDE = 256
# Erosão da máscara: tira a franja onde o recorte mistura a peça com o fundo.
ERODE_SIZE = 3
MASK_THRESHOLD = 200
# Poucos pixels não sustentam uma paleta.
MIN_PIXELS = 200
# Corte central usado quando não há máscara boa: ignora as bordas, onde fica o fundo.
CENTER_MARGIN = 0.28
MAX_COLORS = 5
MIN_SHARE = 0.05
# Se a cor dominante da foto estiver mais longe que isso de todas as cores que a pessoa ou o
# modelo nomearam, a foto é considerada enganosa (sombra, fundo) e vale o vocabulário.
NAMED_COLOR_MAX_DELTA_E = 30.0

SOURCE_MASK = "mask"
SOURCE_CENTER = "center"
SOURCE_VOCABULARY = "vocabulary"
SOURCE_NONE = "none"


@dataclass(frozen=True)
class PaletteResult:
    colors: tuple[Color, ...]
    source: str  # mask, center, vocabulary ou none


def vocabulary_palette(names: Sequence[str]) -> tuple[Color, ...]:
    """Cores do vocabulário para os nomes dados (a primeira é a principal). Ignora os fora dele."""
    found: list[Color] = []
    for name in names:
        color = Color.from_name(name)
        if color is not None and all(color.rgb != other.rgb for other in found):
            found.append(color)
    weights = [len(found) - i for i in range(len(found))]
    total = sum(weights) or 1
    return tuple(c.with_share(w / total) for c, w in zip(found, weights, strict=True))


def _quantize(pixels: list[tuple[int, int, int]]) -> tuple[Color, ...]:
    strip = Image.new("RGB", (len(pixels), 1))
    strip.putdata(pixels)
    quantized = strip.quantize(colors=MAX_COLORS, method=Image.Quantize.MEDIANCUT)
    palette = quantized.getpalette() or []
    counts = quantized.getcolors() or []
    total = len(pixels)
    found = [
        Color.from_rgb(tuple(palette[i * 3 : i * 3 + 3]), share=count / total)
        for count, i in counts
    ]
    found = [c for c in found if c.share >= MIN_SHARE]
    found.sort(key=lambda c: (-c.share, c.rgb))
    norm = sum(c.share for c in found) or 1.0
    return tuple(c.with_share(c.share / norm) for c in found)


def _work_image(image: Image.Image) -> Image.Image:
    work = image.convert("RGB")
    work.thumbnail((WORK_SIDE, WORK_SIDE))
    return work


def _mask_pixels(work: Image.Image, mask: Image.Image) -> list[tuple[int, int, int]]:
    resized = mask.convert("L").resize(work.size, Image.Resampling.NEAREST)
    eroded = resized.filter(ImageFilter.MinFilter(ERODE_SIZE))
    return [
        px
        for px, keep in zip(work.getdata(), eroded.getdata(), strict=True)
        if keep > MASK_THRESHOLD
    ]


def _center_pixels(work: Image.Image) -> list[tuple[int, int, int]]:
    w, h = work.size
    box = (
        int(w * CENTER_MARGIN),
        int(h * CENTER_MARGIN),
        int(w * (1 - CENTER_MARGIN)),
        int(h * (1 - CENTER_MARGIN)),
    )
    return list(work.crop(box).getdata())


def _agrees_with_names(palette: Sequence[Color], named: Sequence[Color]) -> bool:
    if not named or not palette:
        return True
    dominant = palette[0]
    return min(delta_e_2000(dominant, n) for n in named) <= NAMED_COLOR_MAX_DELTA_E


def build_palette(
    image: Image.Image | None,
    mask: Image.Image | None = None,
    named_colors: Sequence[str] = (),
    *,
    user_edited: bool = False,
) -> PaletteResult:
    """Paleta da peça, da fonte mais confiável para a menos.

    1. Cor que a pessoa editou: vale o vocabulário, a foto não a contradiz.
    2. Foto com máscara boa, e a cor dominante concorda com os nomes dados.
    3. Corte central da foto, com a mesma conferência.
    4. Vocabulário a partir dos nomes. Sem nomes e sem foto útil: paleta vazia.
    """
    named = vocabulary_palette(named_colors)
    if user_edited or image is None:
        return PaletteResult(named, SOURCE_VOCABULARY if named else SOURCE_NONE)

    work = _work_image(image)
    candidates: list[tuple[str, list[tuple[int, int, int]]]] = []
    if mask is not None:
        candidates.append((SOURCE_MASK, _mask_pixels(work, mask)))
    candidates.append((SOURCE_CENTER, _center_pixels(work)))

    for source, pixels in candidates:
        if len(pixels) < MIN_PIXELS:
            continue
        palette = _quantize(pixels)
        if palette and _agrees_with_names(palette, named):
            return PaletteResult(palette, source)

    return PaletteResult(named, SOURCE_VOCABULARY if named else SOURCE_NONE)
