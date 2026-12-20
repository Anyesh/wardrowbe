"""Recorte da peça: pede a máscara a um provedor de remoção de fundo e valida o resultado.

O provedor é qualquer objeto com `remove(image) -> imagem RGBA`, como os de
`app.services.background_removal`. Este módulo não importa o rembg nem faz chamadas HTTP.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

from PIL import Image

logger = logging.getLogger(__name__)

# Lado maior da imagem enviada ao provedor: a máscara só alimenta a paleta, e o modelo
# redimensiona para 320 px de qualquer forma.
CUTOUT_MAX_SIDE = 800
ALPHA_THRESHOLD = 200
# Cobertura fora desta faixa indica máscara inútil (nada reconhecido, ou o quadro todo).
MIN_COVERAGE = 0.03
MAX_COVERAGE = 0.97


class CutoutProvider(Protocol):
    def remove(self, image: Image.Image) -> Image.Image: ...


@dataclass(frozen=True)
class CutoutResult:
    mask: Image.Image | None  # modo "L", mesmo tamanho da imagem enviada; None se descartada
    coverage: float | None  # fração de pixels da peça; None se o provedor falhou
    reason: str | None = None  # provider_error, no_alpha ou implausible_coverage


def cut_out(image: Image.Image, provider: CutoutProvider) -> CutoutResult:
    """Máscara da peça, ou um resultado sem máscara dizendo por quê. Nunca levanta."""
    work = image.convert("RGB")
    work.thumbnail((CUTOUT_MAX_SIDE, CUTOUT_MAX_SIDE))
    try:
        result = provider.remove(work)
    except Exception as exc:
        logger.warning("Remoção de fundo falhou: %s", exc)
        return CutoutResult(None, None, "provider_error")

    if result.mode != "RGBA":
        return CutoutResult(None, None, "no_alpha")

    mask = result.getchannel("A")
    hits = sum(1 for value in mask.getdata() if value > ALPHA_THRESHOLD)
    coverage = hits / (mask.width * mask.height)
    if not MIN_COVERAGE <= coverage <= MAX_COVERAGE:
        return CutoutResult(None, round(coverage, 4), "implausible_coverage")
    return CutoutResult(mask, round(coverage, 4))
