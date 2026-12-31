from pydantic import BaseModel, Field

from app.schemas.item import ItemUpdate


class LookupRequest(BaseModel):
    # Left out, the search uses the item's own brand, name and tags.
    query: str | None = Field(None, max_length=200)


class LookupCandidate(BaseModel):
    title: str
    url: str
    site: str
    image_url: str
    thumbnail_url: str


class LookupResponse(BaseModel):
    query: str
    candidates: list[LookupCandidate]


class LookupDetailsRequest(BaseModel):
    url: str = Field(max_length=2000)


class LookupDetails(BaseModel):
    # False when the shop did not let its page be read, so only the search result is known.
    page_read: bool
    name: str | None = None
    brand: str | None = None
    color: str | None = None
    material: str | None = None
    price: str | None = None
    currency: str | None = None
    description: str | None = None
    image_urls: list[str] = Field(default_factory=list)


class LookupApplyRequest(BaseModel):
    # Left out, the item keeps its main photo.
    image_url: str | None = Field(None, max_length=2000)
    item: ItemUpdate
