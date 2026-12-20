"""Testes de cor, paleta e recorte do motor de grafo. Não usam banco nem rede."""

import pytest
from PIL import Image, ImageDraw

from app.services.wardrobe_graph.color_math import (
    Color,
    delta_e_2000,
    harmony,
    hue_distance,
    is_neutral,
    nearest_vocabulary_color,
    palette_harmony,
    rgb_to_lab,
    vocabulary_colors,
)
from app.services.wardrobe_graph.garment_cutout import cut_out
from app.services.wardrobe_graph.palette import (
    SOURCE_CENTER,
    SOURCE_MASK,
    SOURCE_NONE,
    SOURCE_VOCABULARY,
    build_palette,
    vocabulary_palette,
)


def lab(lightness, a, b):
    return Color(lightness, a, b, (0, 0, 0))


class TestColorMath:
    # Pares publicados por Sharma, Wu e Dalal (2005), a referência da CIEDE2000.
    @pytest.mark.parametrize(
        "p,q,expected",
        [
            ((50, 2.6772, -79.7751), (50, 0, -82.7485), 2.0425),
            ((50, 2.5, 0), (73, 25, -18), 27.1492),
            ((50, 2.5, 0), (50, 0, -2.5), 4.3065),
            ((2.0776, 0.0795, -1.1350), (0.9033, -0.0636, -0.5514), 0.9082),
        ],
    )
    def test_delta_e_2000_matches_published_pairs(self, p, q, expected):
        assert delta_e_2000(lab(*p), lab(*q)) == pytest.approx(expected, abs=1e-4)

    def test_delta_e_is_symmetric_and_zero_for_equal_colors(self):
        a, b = Color.from_hex("#1B2A4A"), Color.from_hex("#C44536")
        assert delta_e_2000(a, b) == pytest.approx(delta_e_2000(b, a))
        assert delta_e_2000(a, a) == 0

    def test_white_and_black_in_lab(self):
        assert rgb_to_lab((255, 255, 255)) == pytest.approx((100, 0, 0), abs=0.05)
        assert rgb_to_lab((0, 0, 0)) == pytest.approx((0, 0, 0), abs=0.05)

    def test_hsl_of_pure_red(self):
        assert Color.from_rgb((255, 0, 0)).hsl == (0.0, 100.0, 50.0)

    def test_from_name_accepts_aliases_and_rejects_unknown(self):
        assert Color.from_name("Grey").rgb == Color.from_name("gray").rgb
        assert Color.from_name("magenta neon") is None

    def test_navy_is_neutral_despite_its_chroma_but_red_is_not(self):
        navy, red = Color.from_name("navy"), Color.from_name("red")
        assert navy.chroma > Color.from_name("light-blue").chroma
        assert is_neutral(navy)
        assert not is_neutral(red)

    def test_nearest_vocabulary_color_of_a_vocabulary_color_is_itself(self):
        for name, color in vocabulary_colors().items():
            assert nearest_vocabulary_color(color) == (name, 0)

    def test_hue_distance_wraps_around(self):
        a, b = Color.from_rgb((255, 0, 40)), Color.from_rgb((255, 40, 0))
        assert hue_distance(a, b) < 30

    def test_harmony_kinds(self):
        red, orange, green = (Color.from_name(n) for n in ("red", "orange", "green"))
        assert harmony(red, Color.from_name("black")).kind == "neutral"
        assert harmony(red, orange).kind in {"monochromatic", "analogous"}
        assert harmony(red, green).kind != "neutral"
        assert harmony(Color.from_name("red"), Color.from_name("blue")).kind in {
            "clash",
            "complementary",
        }

    def test_palette_harmony_without_colors_is_unknown(self):
        assert palette_harmony([], [Color.from_name("red")]).kind == "unknown"
        assert palette_harmony([], []).score == 0.5

    def test_palette_harmony_is_deterministic(self):
        a = vocabulary_palette(["navy", "white"])
        b = vocabulary_palette(["red", "beige"])
        assert palette_harmony(a, b) == palette_harmony(a, b)


def _shirt_photo():
    """Peça azul-marinho no centro, sobre fundo claro."""
    image = Image.new("RGB", (400, 400), (235, 232, 226))
    ImageDraw.Draw(image).rectangle((100, 60, 300, 360), fill=(27, 42, 74))
    return image


def _shirt_mask():
    mask = Image.new("L", (400, 400), 0)
    ImageDraw.Draw(mask).rectangle((100, 60, 300, 360), fill=255)
    return mask


class TestBuildPalette:
    def test_mask_isolates_the_garment_from_the_background(self):
        result = build_palette(_shirt_photo(), _shirt_mask(), ["navy"])
        assert result.source == SOURCE_MASK
        assert nearest_vocabulary_color(result.colors[0])[0] == "navy"
        assert result.colors[0].share > 0.9

    def test_without_mask_the_center_crop_is_used(self):
        result = build_palette(_shirt_photo(), None, ["navy"])
        assert result.source == SOURCE_CENTER
        assert nearest_vocabulary_color(result.colors[0])[0] == "navy"

    def test_a_useless_mask_falls_back_to_the_center_crop(self):
        result = build_palette(_shirt_photo(), Image.new("L", (400, 400), 0), ["navy"])
        assert result.source == SOURCE_CENTER

    def test_a_photo_that_contradicts_the_name_falls_back_to_the_vocabulary(self):
        # A peça foi nomeada "red", mas a foto mostra azul-marinho: vale o vocabulário.
        result = build_palette(_shirt_photo(), _shirt_mask(), ["red"])
        assert result.source == SOURCE_VOCABULARY
        assert nearest_vocabulary_color(result.colors[0])[0] == "red"

    def test_user_edited_color_ignores_the_photo(self):
        result = build_palette(_shirt_photo(), _shirt_mask(), ["red"], user_edited=True)
        assert result.source == SOURCE_VOCABULARY
        assert nearest_vocabulary_color(result.colors[0])[0] == "red"

    def test_without_photo_uses_names_in_order_of_importance(self):
        result = build_palette(None, None, ["navy", "white"])
        assert result.source == SOURCE_VOCABULARY
        assert [nearest_vocabulary_color(c)[0] for c in result.colors] == ["navy", "white"]
        assert result.colors[0].share > result.colors[1].share
        assert sum(c.share for c in result.colors) == pytest.approx(1)

    def test_piece_without_any_extractable_color_has_an_empty_palette(self):
        result = build_palette(None, None, [])
        assert result.source == SOURCE_NONE and result.colors == ()

    def test_names_outside_the_vocabulary_are_ignored(self):
        assert vocabulary_palette(["teal-ish", "navy"])[0].rgb == Color.from_name("navy").rgb
        assert build_palette(None, None, ["teal-ish"]).source == SOURCE_NONE

    def test_same_input_gives_the_same_palette(self):
        first = build_palette(_shirt_photo(), _shirt_mask(), ["navy"])
        assert first == build_palette(_shirt_photo(), _shirt_mask(), ["navy"])

    def test_mask_of_a_different_size_still_works(self):
        small = _shirt_mask().resize((100, 100))
        assert build_palette(_shirt_photo(), small, ["navy"]).source == SOURCE_MASK


class _Provider:
    def __init__(self, alpha_box=None, error=None, mode="RGBA"):
        self.alpha_box, self.error, self.mode = alpha_box, error, mode

    def remove(self, image):
        if self.error:
            raise self.error
        out = image.convert(self.mode)
        if self.mode == "RGBA":
            alpha = Image.new("L", image.size, 0)
            if self.alpha_box:
                x0, y0, x1, y1 = self.alpha_box
                w, h = image.size
                ImageDraw.Draw(alpha).rectangle((x0 * w, y0 * h, x1 * w, y1 * h), fill=255)
            out.putalpha(alpha)
        return out


class TestCutOut:
    def test_returns_the_mask_and_its_coverage(self):
        result = cut_out(_shirt_photo(), _Provider((0.25, 0.15, 0.75, 0.9)))
        assert result.reason is None and result.mask is not None
        assert result.coverage == pytest.approx(0.375, abs=0.02)

    def test_provider_failure_does_not_raise(self):
        result = cut_out(_shirt_photo(), _Provider(error=RuntimeError("fora do ar")))
        assert (result.mask, result.coverage, result.reason) == (None, None, "provider_error")

    def test_empty_cutout_is_discarded(self):
        result = cut_out(_shirt_photo(), _Provider(alpha_box=None))
        assert result.mask is None and result.reason == "implausible_coverage"

    def test_whole_frame_cutout_is_discarded(self):
        result = cut_out(_shirt_photo(), _Provider((0, 0, 1, 1)))
        assert result.mask is None and result.reason == "implausible_coverage"

    def test_provider_without_alpha_is_reported(self):
        assert cut_out(_shirt_photo(), _Provider(mode="RGB")).reason == "no_alpha"

    def test_large_photo_is_shrunk_before_reaching_the_provider(self):
        seen = []

        class Spy(_Provider):
            def remove(self, image):
                seen.append(image.size)
                return super().remove(image)

        cut_out(Image.new("RGB", (3000, 2000), "white"), Spy((0.2, 0.2, 0.8, 0.8)))
        assert max(seen[0]) <= 800

    def test_cutout_feeds_the_palette_end_to_end(self):
        photo = _shirt_photo()
        cutout = cut_out(photo, _Provider((0.25, 0.15, 0.75, 0.9)))
        result = build_palette(photo, cutout.mask, ["navy"])
        assert result.source == SOURCE_MASK
