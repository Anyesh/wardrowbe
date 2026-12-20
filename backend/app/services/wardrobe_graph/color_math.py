"""Matemática de cor: sRGB -> CIELAB (D65), CIEDE2000 e harmonia entre cores.

Módulo puro: não acessa banco, rede nem disco além do vocabulário de cores do projeto.
"""

from __future__ import annotations

import colorsys
import json
from collections.abc import Sequence
from dataclasses import dataclass
from math import atan2, cos, degrees, exp, hypot, radians, sin, sqrt
from pathlib import Path

from app.utils.garment_vocabulary import normalize_color

_VOCABULARY_PATH = Path(__file__).resolve().parents[2] / "data" / "garment_vocabulary.json"

# Cores que combinam com quase tudo. Decisão por proximidade a uma cor do vocabulário, e não
# por saturação: o "navy" tem croma (22) maior que o "light-blue" (21), mas funciona como neutro.
NEUTRAL_NAMES = frozenset(
    {"black", "white", "gray", "silver", "cream", "beige", "tan", "navy", "brown"}
)
# ΔE máximo entre uma cor e um neutro do vocabulário para ela ainda contar como neutra.
NEUTRAL_MAX_DELTA_E = 20.0
# Abaixo deste croma a cor é neutra mesmo sem parecer com nenhuma do vocabulário.
NEUTRAL_MAX_CHROMA = 8.0
# Cores com menos que esta fatia da peça não entram na comparação de harmonia.
MIN_DOMINANT_SHARE = 0.15


@dataclass(frozen=True)
class Color:
    """Uma cor em CIELAB, com o sRGB de origem e a fatia da peça que ela ocupa (0 a 1)."""

    l: float  # noqa: E741 - notação CIE (L*, a*, b*)
    a: float
    b: float
    rgb: tuple[int, int, int]
    share: float = 1.0

    @classmethod
    def from_rgb(cls, rgb: Sequence[int], share: float = 1.0) -> Color:
        r, g, b = (max(0, min(255, int(c))) for c in rgb)
        lab = rgb_to_lab((r, g, b))
        return cls(lab[0], lab[1], lab[2], (r, g, b), share)

    @classmethod
    def from_hex(cls, value: str, share: float = 1.0) -> Color:
        h = value.lstrip("#")
        return cls.from_rgb(tuple(int(h[i : i + 2], 16) for i in (0, 2, 4)), share)

    @classmethod
    def from_name(cls, name: str, share: float = 1.0) -> Color | None:
        """Cor do vocabulário a partir de um nome (aceita apelidos como "grey"). None se fora dele."""
        canonical = normalize_color(name)
        base = _VOCABULARY.get(canonical) if canonical else None
        if base is None:
            return None
        return cls(base.l, base.a, base.b, base.rgb, share)

    @property
    def chroma(self) -> float:
        return hypot(self.a, self.b)

    @property
    def hue(self) -> float:
        """Ângulo de matiz no plano a*b, de 0 a 360."""
        return degrees(atan2(self.b, self.a)) % 360

    @property
    def hsl(self) -> tuple[float, float, float]:
        """(h 0-360, s 0-100, l 0-100)."""
        h, lightness, s = colorsys.rgb_to_hls(*(c / 255 for c in self.rgb))
        return round(h * 360, 1), round(s * 100, 1), round(lightness * 100, 1)

    def with_share(self, share: float) -> Color:
        return Color(self.l, self.a, self.b, self.rgb, share)

    def to_lab_dict(self) -> dict[str, float]:
        return {
            "l": round(self.l, 2),
            "a": round(self.a, 2),
            "b": round(self.b, 2),
            "share": round(self.share, 4),
            "rgb": list(self.rgb),
        }

    @classmethod
    def from_lab_dict(cls, data: dict) -> Color:
        """Inverso de `to_lab_dict`, para ler a paleta gravada no banco."""
        return cls(
            float(data["l"]),
            float(data["a"]),
            float(data["b"]),
            tuple(int(c) for c in data["rgb"]),  # type: ignore[arg-type]
            float(data.get("share", 1.0)),
        )

    def to_hsl_dict(self) -> dict[str, float]:
        h, s, lightness = self.hsl
        return {"h": h, "s": s, "l": lightness, "share": round(self.share, 4)}


def rgb_to_lab(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    """sRGB (0-255) para CIELAB com iluminante D65."""

    def linear(c: int) -> float:
        v = c / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(c) for c in rgb)
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _load_vocabulary() -> dict[str, Color]:
    data = json.loads(_VOCABULARY_PATH.read_text())
    return {entry["value"]: Color.from_hex(entry["hex"]) for entry in data["colors"]}


_VOCABULARY: dict[str, Color] = _load_vocabulary()


def vocabulary_colors() -> dict[str, Color]:
    return dict(_VOCABULARY)


def delta_e_2000(p: Color, q: Color) -> float:
    """Diferença de cor CIEDE2000 (Sharma, Wu e Dalal, 2005)."""
    cm = (hypot(p.a, p.b) + hypot(q.a, q.b)) / 2
    g = 0.5 * (1 - sqrt(cm**7 / (cm**7 + 25**7)))
    a1p, a2p = (1 + g) * p.a, (1 + g) * q.a
    c1, c2 = hypot(a1p, p.b), hypot(a2p, q.b)
    h1 = degrees(atan2(p.b, a1p)) % 360 if c1 else 0.0
    h2 = degrees(atan2(q.b, a2p)) % 360 if c2 else 0.0
    dl, dc = q.l - p.l, c2 - c1
    dh = 0.0
    if c1 * c2:
        dh = h2 - h1
        dh += 360 if dh < -180 else -360 if dh > 180 else 0
    d_big_h = 2 * sqrt(c1 * c2) * sin(radians(dh / 2))
    lm, cpm = (p.l + q.l) / 2, (c1 + c2) / 2
    hm = h1 + h2
    if c1 * c2:
        hm = hm / 2 if abs(h1 - h2) <= 180 else (hm + 360) / 2 if hm < 360 else (hm - 360) / 2
    t = (
        1
        - 0.17 * cos(radians(hm - 30))
        + 0.24 * cos(radians(2 * hm))
        + 0.32 * cos(radians(3 * hm + 6))
        - 0.2 * cos(radians(4 * hm - 63))
    )
    sl = 1 + 0.015 * (lm - 50) ** 2 / sqrt(20 + (lm - 50) ** 2)
    sc, sh = 1 + 0.045 * cpm, 1 + 0.015 * cpm * t
    rt = -2 * sqrt(cpm**7 / (cpm**7 + 25**7)) * sin(radians(60 * exp(-(((hm - 275) / 25) ** 2))))
    return sqrt(
        (dl / sl) ** 2 + (dc / sc) ** 2 + (d_big_h / sh) ** 2 + rt * (dc / sc) * (d_big_h / sh)
    )


def nearest_vocabulary_color(color: Color) -> tuple[str, float]:
    """Nome da cor do vocabulário mais próxima e o ΔE até ela. Empate: ordem alfabética."""
    return min(
        ((name, delta_e_2000(color, ref)) for name, ref in _VOCABULARY.items()),
        key=lambda item: (item[1], item[0]),
    )


def is_neutral(color: Color) -> bool:
    if color.chroma < NEUTRAL_MAX_CHROMA:
        return True
    name, distance = nearest_vocabulary_color(color)
    return name in NEUTRAL_NAMES and distance <= NEUTRAL_MAX_DELTA_E


def hue_distance(a: Color, b: Color) -> float:
    diff = abs(a.hue - b.hue) % 360
    return 360 - diff if diff > 180 else diff


@dataclass(frozen=True)
class Harmony:
    kind: str  # neutral, monochromatic, analogous, complementary, clash, unknown
    score: float  # 0 a 1


UNKNOWN_HARMONY = Harmony("unknown", 0.5)


def harmony(a: Color, b: Color) -> Harmony:
    """Harmonia entre duas cores: neutra, monocromática, análoga, complementar ou conflito."""
    if is_neutral(a) or is_neutral(b):
        both = is_neutral(a) and is_neutral(b)
        return Harmony("neutral", 0.85 if both else 0.9)
    dh = hue_distance(a, b)
    if dh <= 15:
        return Harmony("monochromatic", 0.9)
    if dh <= 45:
        return Harmony("analogous", 0.85)
    if dh >= 150:
        return Harmony("complementary", 0.75)
    return Harmony("clash", 0.55 if dh <= 90 else 0.35)


def dominant_colors(colors: Sequence[Color]) -> list[Color]:
    """Cores que contam na comparação, com as fatias renormalizadas para somar 1."""
    ordered = sorted(colors, key=lambda c: (-c.share, c.rgb))
    kept = [c for c in ordered if c.share >= MIN_DOMINANT_SHARE] or ordered[:1]
    total = sum(c.share for c in kept) or 1.0
    return [c.with_share(c.share / total) for c in kept]


def palette_harmony(a: Sequence[Color], b: Sequence[Color]) -> Harmony:
    """Harmonia entre duas paletas, ponderada pela fatia de cada cor. Sem cor: "unknown"."""
    if not a or not b:
        return UNKNOWN_HARMONY
    score = 0.0
    best: tuple[float, Harmony] | None = None
    for ca in dominant_colors(a):
        for cb in dominant_colors(b):
            h = harmony(ca, cb)
            weight = ca.share * cb.share
            score += weight * h.score
            if best is None or weight > best[0]:
                best = (weight, h)
    assert best is not None
    return Harmony(best[1].kind, round(score, 4))
