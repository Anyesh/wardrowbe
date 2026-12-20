"""Motor determinístico de grafo e harmonia de cores (CIELAB/HSL) do guarda-roupa.

Módulo isolado: não importa modelos SQLAlchemy, filas nem o serviço de IA. O código do
Wardrowbe converte suas peças em `GraphPiece` e chama o motor; nada aqui chama um LLM.
"""

from app.services.wardrobe_graph.compatibility import ENGINE_VERSION, compute_edge
from app.services.wardrobe_graph.domain import Edge, GraphPiece, Reason, piece_from_names
from app.services.wardrobe_graph.garment_cutout import CutoutResult, cut_out
from app.services.wardrobe_graph.graph_engine import (
    GapReport,
    OutfitCandidate,
    WardrobeGraph,
    analyze_gaps,
    count_outfits,
    generate_outfits,
)
from app.services.wardrobe_graph.palette import PaletteResult, build_palette

__all__ = [
    "ENGINE_VERSION",
    "CutoutResult",
    "Edge",
    "GapReport",
    "GraphPiece",
    "OutfitCandidate",
    "PaletteResult",
    "Reason",
    "WardrobeGraph",
    "analyze_gaps",
    "build_palette",
    "compute_edge",
    "count_outfits",
    "cut_out",
    "generate_outfits",
    "piece_from_names",
]
