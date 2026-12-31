"""Find a product online that matches an item, so its photo and details can be filled in.

The search itself is behind LookupProvider. The picked shop page is read once, as a plain visitor
that says what it is. A shop that refuses is left alone: the person still has the search result.
"""

import json
import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.config import get_settings
from app.models.item import ClothingItem
from app.schemas.color import COLOR_NAME_MAX_LENGTH
from app.utils.errors import Coded
from app.utils.garment_vocabulary import MATERIALS, normalize_color
from app.utils.safe_fetch import FetchError, safe_fetch

logger = logging.getLogger(__name__)

USER_AGENT = "Wardrowbe/1.0 (+https://github.com/Anyesh/wardrowbe)"
MAX_CANDIDATES = 12
MAX_QUERY_LENGTH = 200
# ItemTags.source_url, where the link of the chosen product is kept.
MAX_LINK_LENGTH = 500
SEARCH_TIMEOUT_SECONDS = 15
MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024

BRAVE_IMAGE_SEARCH_URL = "https://api.search.brave.com/res/v1/images/search"


class LookupFailedError(Coded, Exception):
    code = "ITEM_LOOKUP_FAILED"


@dataclass(frozen=True)
class Candidate:
    title: str
    url: str
    image_url: str
    thumbnail_url: str

    @property
    def site(self) -> str:
        return (urlsplit(self.url).hostname or "").removeprefix("www.")


@dataclass
class ProductDetails:
    name: str | None = None
    brand: str | None = None
    color: str | None = None
    material: str | None = None
    price: str | None = None
    currency: str | None = None
    description: str | None = None
    image_urls: list[str] = field(default_factory=list)


class LookupProvider(ABC):
    @abstractmethod
    async def search(self, client: httpx.AsyncClient, query: str) -> list[dict[str, Any]]:
        """Return raw results with the keys title, url, image_url and thumbnail_url."""


class SearxngProvider(LookupProvider):
    """A SearXNG instance the operator runs. Its `json` output format must be switched on."""

    def __init__(self, url: str):
        self.url = url.rstrip("/")

    async def search(self, client: httpx.AsyncClient, query: str) -> list[dict[str, Any]]:
        response = await client.get(
            f"{self.url}/search",
            params={"q": query, "format": "json", "categories": "images", "safesearch": 1},
        )
        response.raise_for_status()
        return [
            {
                "title": result.get("title"),
                "url": result.get("url"),
                "image_url": result.get("img_src"),
                "thumbnail_url": result.get("thumbnail_src"),
            }
            for result in response.json()["results"]
        ]


class BraveProvider(LookupProvider):
    def __init__(self, api_key: str):
        self.api_key = api_key

    async def search(self, client: httpx.AsyncClient, query: str) -> list[dict[str, Any]]:
        response = await client.get(
            BRAVE_IMAGE_SEARCH_URL,
            params={"q": query, "count": 30, "safesearch": "strict"},
            headers={"X-Subscription-Token": self.api_key},
        )
        response.raise_for_status()
        return [
            {
                "title": result.get("title"),
                "url": result.get("url"),
                "image_url": (result.get("properties") or {}).get("url"),
                "thumbnail_url": (result.get("thumbnail") or {}).get("src"),
            }
            for result in response.json().get("results") or []
        ]


def get_lookup_provider() -> LookupProvider | None:
    """The configured search provider, or None when item lookup is off."""
    settings = get_settings()
    if settings.item_lookup_provider == "searxng" and settings.item_lookup_url:
        return SearxngProvider(settings.item_lookup_url)
    if settings.item_lookup_provider == "brave" and settings.item_lookup_api_key:
        return BraveProvider(settings.item_lookup_api_key)
    return None


def default_query(item: ClothingItem) -> str:
    """What to search for: the brand and name, or what the photo showed when there is no name."""
    tags = item.tags or {}
    kind = item.subtype or (item.type if item.type != "unknown" else None)
    if item.name:
        words = [item.brand, item.name]
        # A name such as "Alpine" says nothing about what it is.
        if kind and not set(_words(kind)) & set(_words(item.name)):
            words.append(kind)
    else:
        words = [item.brand, item.primary_color, tags.get("pattern"), tags.get("material"), kind]
        words = [word for word in words if word and word != "solid"]
        if not kind and not item.brand:
            return ""
    return " ".join(str(word).replace("-", " ") for word in words if word)[:MAX_QUERY_LENGTH]


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


async def find_candidates(
    provider: LookupProvider, query: str, transport: httpx.AsyncBaseTransport | None = None
) -> list[Candidate]:
    # The operator chose this address, so it may well be a private one.
    async with httpx.AsyncClient(
        timeout=SEARCH_TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT}, transport=transport
    ) as client:
        try:
            results = await provider.search(client, query)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError) as e:
            # The type only: the message of an HTTP error holds the address and the query.
            logger.warning("Item lookup search failed: %s", type(e).__name__)
            raise LookupFailedError("The search did not answer") from None

    candidates: list[Candidate] = []
    seen: set[str] = set()
    for result in results:
        url, image_url = _https_url(result["url"]), _https_url(result["image_url"])
        if not url or not image_url or len(url) > MAX_LINK_LENGTH or image_url in seen:
            continue
        seen.add(image_url)
        candidates.append(
            Candidate(
                title=_text(result["title"], 200) or "",
                url=url,
                image_url=image_url,
                thumbnail_url=_https_url(result["thumbnail_url"]) or image_url,
            )
        )
        if len(candidates) == MAX_CANDIDATES:
            break
    return candidates


async def fetch_details(
    url: str, transport: httpx.AsyncBaseTransport | None = None
) -> ProductDetails | None:
    """Read the product off a shop page, or None when the page cannot be read."""
    try:
        page = await safe_fetch(
            url,
            max_bytes=MAX_PAGE_BYTES,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
            transport=transport,
        )
    except FetchError as e:
        logger.info("Item lookup could not read a shop page: %s", e)
        return None
    if page.content_type not in ("text/html", "application/xhtml+xml"):
        return None
    try:
        html = page.content.decode(page.encoding or "utf-8", errors="replace")
    except LookupError:
        html = page.content.decode("utf-8", errors="replace")
    return parse_product(html, page.url)


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.json_ld: list[str] = []
        self._in_json_ld = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "meta":
            key = (values.get("property") or values.get("name") or "").lower()
            if key and values.get("content"):
                self.meta.setdefault(key, values["content"])
        elif tag == "script" and values.get("type", "").strip().lower() == "application/ld+json":
            self._in_json_ld = True
            self.json_ld.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_json_ld = False

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self.json_ld[-1] += data


def parse_product(html: str, page_url: str) -> ProductDetails:
    """Read schema.org product data, and Open Graph tags for whatever that leaves out."""
    parser = _PageParser()
    parser.feed(html)

    product: dict[str, Any] = {}
    for block in parser.json_ld:
        try:
            data = json.loads(block)
        except (ValueError, RecursionError):
            continue
        product = next(_products(data), {})
        if product:
            break

    # A product sold in several colours or sizes keeps the shared facts on the group.
    variants = product.get("hasVariant")
    variant = variants[0] if isinstance(variants, list) and variants else variants
    variant = variant if isinstance(variant, dict) else {}
    price, currency = _price(product.get("offers") or variant.get("offers"))
    meta = parser.meta
    images = [*_images(product.get("image")), *_images(variant.get("image"))]
    if meta.get("og:image"):
        images.append(meta["og:image"])
    absolute = (_https_url(urljoin(page_url, image)) for image in images[:10])

    return ProductDetails(
        name=_text(product.get("name") or meta.get("og:title"), 100),
        brand=_text(_name_of(product.get("brand")) or meta.get("product:brand"), 100),
        # A group names no colour of its own, and guessing one of its variants would be wrong.
        color=_color(product.get("color") or meta.get("product:color")),
        material=_material(product.get("material") or variant.get("material")),
        price=price or _amount(meta.get("product:price:amount")),
        currency=currency or _currency(meta.get("product:price:currency")),
        description=_text(product.get("description") or meta.get("og:description"), 500),
        image_urls=list(dict.fromkeys(image for image in absolute if image))[:6],
    )


def _products(data: Any, depth: int = 0) -> Iterator[dict[str, Any]]:
    if depth > 4:
        return
    if isinstance(data, list):
        for entry in data:
            yield from _products(entry, depth + 1)
    elif isinstance(data, dict):
        kinds = data.get("@type")
        kinds = kinds if isinstance(kinds, list) else [kinds]
        if any(kind in ("Product", "ProductGroup") for kind in kinds):
            yield data
        for key in ("@graph", "mainEntity"):
            yield from _products(data.get(key), depth + 1)


def _name_of(value: Any) -> Any:
    if isinstance(value, list):
        value = value[0] if value else None
    return value.get("name") if isinstance(value, dict) else value


def _images(value: Any) -> list[str]:
    entries = value if isinstance(value, list) else [value]
    urls = [entry.get("url") if isinstance(entry, dict) else entry for entry in entries]
    return [url for url in urls if isinstance(url, str) and url]


def _price(offers: Any) -> tuple[str | None, str | None]:
    offer = offers[0] if isinstance(offers, list) and offers else offers
    if not isinstance(offer, dict):
        return None, None
    amount = _amount(offer.get("price") or offer.get("lowPrice"))
    return amount, _currency(offer.get("priceCurrency")) if amount else None


def _amount(value: Any) -> str | None:
    text = str(value or "").strip()
    # schema.org asks for a plain number. "1.299,00" could be read two ways, so it is left out.
    return text if re.fullmatch(r"\d{1,8}(\.\d{1,2})?", text, re.ASCII) else None


def _currency(value: Any) -> str | None:
    text = str(value or "").strip().upper()
    return text if re.fullmatch(r"[A-Z]{3}", text) else None


def _color(value: Any) -> str | None:
    text = _text(value, COLOR_NAME_MAX_LENGTH)
    if not text:
        return None
    # "Navy Blue Heather" and "Black/White" still say which colour comes first.
    words = _words(text)
    pairs = [" ".join(pair) for pair in zip(words, words[1:], strict=False)]
    return next((c for c in map(normalize_color, [text, *pairs, *words]) if c), None)


def _material(value: Any) -> str | None:
    words = _words(_text(_name_of(value), 200) or "")
    return next((word for word in words if word in MATERIALS), None)


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    # Shops put markup, and markup escaped twice, into these fields.
    plain = re.sub(r"<[^<>]*>", " ", unescape(value))
    plain = "".join(char if char.isprintable() else " " for char in plain)
    return " ".join(plain.split())[:limit].strip() or None


def _https_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.startswith("//"):
        value = f"https:{value}"
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or len(value) > 2000:
        return None
    return value
