from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.utils.signed_urls import sign_optional


class GraphReasonResponse(BaseModel):
    """Justificativa de um look ou aresta: um código estável (o texto fica com o cliente)."""

    code: str
    score: float


class GraphItemSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    type: str
    subtype: str | None = None
    name: str | None = None
    primary_color: str | None = None
    thumbnail_path: str | None = Field(default=None, exclude=True)

    @computed_field
    @property
    def thumbnail_url(self) -> str | None:
        return sign_optional(self.thumbnail_path)


class GraphOutfitResponse(BaseModel):
    silhouette: str
    score: float
    reasons: list[GraphReasonResponse]
    weakest_pair: list[UUID]
    weakest_weight: float
    items: list[GraphItemSummary]


class GraphOutfitListResponse(BaseModel):
    outfits: list[GraphOutfitResponse]
    pieces_in_graph: int


class GraphOrphanResponse(BaseModel):
    item: GraphItemSummary
    outfits: int
    centrality: float


class GraphSuggestionResponse(BaseModel):
    name: str
    type: str
    colors: list[str]  # hex
    formality: str | None = None
    seasons: list[str]
    new_outfits: int


class GraphGapResponse(BaseModel):
    total_outfits: int
    orphans: list[GraphOrphanResponse]
    suggestions: list[GraphSuggestionResponse]


class GraphStatusResponse(BaseModel):
    enabled: bool
    eligible_items: int
    profiled_items: int
    edges: int
    engine_version: str


class GraphResyncResponse(BaseModel):
    queued: int
    failed: int
