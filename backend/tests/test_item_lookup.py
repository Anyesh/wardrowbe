import json
from io import BytesIO
from uuid import uuid4

import httpx
import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import item_lookup as api
from app.config import get_settings
from app.models.item import ClothingItem, ItemImage, ItemStatus, ProcessingKind
from app.models.user import User
from app.services import item_lookup_service as service
from app.services.image_service import ImageService
from app.services.item_lookup_service import (
    BraveProvider,
    LookupFailedError,
    SearxngProvider,
    default_query,
    fetch_details,
    find_candidates,
    get_lookup_provider,
    parse_product,
)
from app.utils.safe_fetch import Fetched, FetchError, FetchRefusedError

PAGE_URL = "https://shop.example/p/1"
IMAGE_URL = "https://cdn.example/1.jpg"


def _jpeg(color=(10, 200, 30)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (400, 400), color).save(buffer, format="JPEG")
    return buffer.getvalue()


async def _make_item(db: AsyncSession, user: User, **values) -> ClothingItem:
    paths = await ImageService().process_and_store(user.id, _jpeg(), "mine.jpg")
    item = ClothingItem(
        user_id=user.id,
        **{"type": "shirt", "status": ItemStatus.ready, "tags": {}, **paths, **values},
    )
    db.add(item)
    await db.commit()
    return item


@pytest.fixture
def lookup_on(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "item_lookup_provider", "searxng")
    monkeypatch.setattr(settings, "item_lookup_url", "http://searxng.internal:8080/")


@pytest.fixture
def photo(monkeypatch):
    """Answers the fetch of the picked photo."""
    answer = {"content": _jpeg((220, 30, 20)), "content_type": "image/jpeg", "error": None}

    async def fetch(url, **_):
        if answer["error"]:
            raise answer["error"]
        return Fetched(url, answer["content"], answer["content_type"], None)

    monkeypatch.setattr(api, "safe_fetch", fetch)
    return answer


# --- the search -----------------------------------------------------------------------------


def test_lookup_is_off_until_a_provider_is_fully_configured(monkeypatch):
    settings = get_settings()
    assert get_lookup_provider() is None
    monkeypatch.setattr(settings, "item_lookup_provider", "brave")
    assert get_lookup_provider() is None
    monkeypatch.setattr(settings, "item_lookup_api_key", "key")
    assert isinstance(get_lookup_provider(), BraveProvider)
    monkeypatch.setattr(settings, "item_lookup_provider", "searxng")
    assert get_lookup_provider() is None
    monkeypatch.setattr(settings, "item_lookup_url", "http://searxng")
    assert isinstance(get_lookup_provider(), SearxngProvider)


@pytest.mark.parametrize(
    ("values", "query"),
    [
        ({"type": "shirt", "brand": "Acme", "name": "Oxford shirt"}, "Acme Oxford shirt"),
        ({"type": "jacket", "brand": "Acme", "name": "Alpine"}, "Acme Alpine jacket"),
        (
            {
                "type": "t-shirt",
                "primary_color": "navy",
                "tags": {"pattern": "striped", "material": "cotton"},
            },
            "navy striped cotton t shirt",
        ),
        ({"type": "shirt", "primary_color": "white", "tags": {"pattern": "solid"}}, "white shirt"),
        ({"type": "unknown", "primary_color": "white"}, ""),
    ],
)
def test_the_search_starts_from_the_name_or_from_what_the_photo_showed(values, query):
    assert default_query(ClothingItem(**values)) == query


async def test_searxng_results_become_candidates():
    def answer(request):
        assert str(request.url).startswith("http://searxng/search?")
        assert request.url.params["q"] == "acme shirt"
        assert request.url.params["format"] == "json"
        good = {"title": "Shirt <b>one</b>", "url": PAGE_URL, "img_src": "//cdn.example/1.jpg"}
        return httpx.Response(
            200,
            json={
                "results": [
                    good,
                    good,
                    {**good, "img_src": "http://cdn.example/insecure.jpg"},
                    {**good, "url": "javascript:alert(1)", "img_src": "https://cdn.example/2.jpg"},
                    {"title": None, "url": PAGE_URL, "img_src": None},
                ]
            },
        )

    (candidate,) = await find_candidates(
        SearxngProvider("http://searxng/"), "acme shirt", httpx.MockTransport(answer)
    )
    assert candidate.title == "Shirt one"
    assert candidate.site == "shop.example"
    assert candidate.image_url == candidate.thumbnail_url == IMAGE_URL


async def test_brave_results_become_candidates():
    def answer(request):
        assert request.headers["x-subscription-token"] == "key"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Shirt",
                        "url": PAGE_URL,
                        "thumbnail": {"src": "https://imgs.example/t.jpg"},
                        "properties": {"url": IMAGE_URL},
                    }
                ]
            },
        )

    (candidate,) = await find_candidates(BraveProvider("key"), "shirt", httpx.MockTransport(answer))
    assert candidate.image_url == IMAGE_URL
    assert candidate.thumbnail_url == "https://imgs.example/t.jpg"


@pytest.mark.parametrize(
    "response",
    [httpx.Response(429), httpx.Response(200, text="<html>"), httpx.Response(200, json=[])],
)
async def test_a_search_that_fails_is_one_plain_error(response, caplog):
    with pytest.raises(LookupFailedError):
        await find_candidates(
            SearxngProvider("http://searxng"),
            "secret words",
            httpx.MockTransport(lambda _: response),
        )
    assert "secret" not in caplog.text


# --- the product page -----------------------------------------------------------------------


def _page(*blocks, head="") -> str:
    scripts = "".join(
        f'<script type="application/ld+json">{b if isinstance(b, str) else json.dumps(b)}</script>'
        for b in blocks
    )
    return f"<html><head>{head}{scripts}</head><body></body></html>"


def test_product_data_is_read_from_the_page():
    details = parse_product(
        _page(
            "{broken",
            {
                "@graph": [
                    {"@type": "WebPage"},
                    {
                        "@type": ["Product"],
                        "name": "Oxford &amp; Co <b>Shirt</b>",
                        "brand": {"@type": "Brand", "name": "Acme"},
                        "color": "Navy Blue Heather",
                        "material": "100% Cotton",
                        "image": ["/a.jpg", {"url": "http://insecure.example/b.jpg"}],
                        "offers": [{"price": 49.95, "priceCurrency": "eur"}],
                        "description": "<p>Soft.</p>\n<p>Warm.</p>",
                    },
                ]
            },
        ),
        PAGE_URL,
    )
    assert details.name == "Oxford & Co Shirt"
    assert details.brand == "Acme"
    assert details.color == "navy"
    assert details.material == "cotton"
    assert (details.price, details.currency) == ("49.95", "EUR")
    assert details.description == "Soft. Warm."
    assert details.image_urls == ["https://shop.example/a.jpg"]


def test_a_product_group_uses_a_variant_for_the_price_but_not_for_the_colour():
    details = parse_product(
        _page(
            {
                "@type": "ProductGroup",
                "name": "Tee",
                "hasVariant": [{"color": "Red", "offers": {"price": "10.00"}, "image": IMAGE_URL}],
            }
        ),
        PAGE_URL,
    )
    assert (details.price, details.color, details.image_urls) == ("10.00", None, [IMAGE_URL])


def test_open_graph_fills_in_what_is_missing():
    head = (
        '<meta property="og:title" content="Wool scarf">'
        f'<meta property="og:image" content="{IMAGE_URL}">'
        '<meta property="product:price:amount" content="1.299,00">'
    )
    details = parse_product(_page(head=head), PAGE_URL)
    assert (details.name, details.image_urls, details.price) == ("Wool scarf", [IMAGE_URL], None)


@pytest.mark.parametrize(
    "data",
    [
        {"@type": "Product", "name": 5, "brand": [], "offers": [], "image": {}, "color": ["x"]},
        {"@type": "Product", "offers": "free", "hasVariant": "none", "material": {"name": 1}},
        [[[[[[{"@type": "Product", "name": "too deep"}]]]]]],
        "text",
        None,
    ],
)
def test_odd_product_data_is_ignored(data):
    details = parse_product(_page(data), PAGE_URL)
    assert details.name is None and details.image_urls == []


async def test_a_page_that_cannot_be_read_gives_nothing(monkeypatch):
    async def refuse(url, **_):
        raise FetchError("status 403")

    monkeypatch.setattr(service, "safe_fetch", refuse)
    assert await fetch_details(PAGE_URL) is None

    async def picture(url, **_):
        return Fetched(url, b"", "image/png", None)

    monkeypatch.setattr(service, "safe_fetch", picture)
    assert await fetch_details(PAGE_URL) is None


# --- the endpoints -------------------------------------------------------------------------


async def test_the_endpoints_are_off_by_default(client, auth_headers, db_session, test_user):
    item = await _make_item(db_session, test_user)
    for path, body in (("", {}), ("/details", {"url": PAGE_URL}), ("/apply", {"item": {}})):
        response = await client.post(
            f"/api/v1/items/{item.id}/lookup{path}", json=body, headers=auth_headers
        )
        assert response.status_code == 503
        assert response.json()["error_code"] == "ITEM_LOOKUP_DISABLED"
    features = (await client.get("/api/v1/health/features")).json()
    assert features["item_lookup"] is False


async def test_searching_and_reading_change_nothing(
    client: AsyncClient, auth_headers, db_session, test_user, lookup_on, monkeypatch
):
    queries = []

    async def search(self, _client, query):
        queries.append(query)
        return [{"title": "A", "url": PAGE_URL, "image_url": IMAGE_URL, "thumbnail_url": None}]

    async def page(url, **_):
        content = _page({"@type": "Product", "name": "A", "brand": "Acme"}).encode()
        return Fetched(url, content, "text/html", "no-such-charset")

    monkeypatch.setattr(SearxngProvider, "search", search)
    monkeypatch.setattr(service, "safe_fetch", page)
    item = await _make_item(db_session, test_user, name="Oxford shirt")
    url = f"/api/v1/items/{item.id}/lookup"

    found = (await client.post(url, json={}, headers=auth_headers)).json()
    assert found["query"] == "Oxford shirt"
    assert found["candidates"][0]["site"] == "shop.example"
    await client.post(url, json={"query": " other   words "}, headers=auth_headers)
    assert queries == ["Oxford shirt", "other words"]

    details = (
        await client.post(f"{url}/details", json={"url": PAGE_URL}, headers=auth_headers)
    ).json()
    assert details["page_read"] is True and details["brand"] == "Acme"

    await db_session.refresh(item)
    assert item.brand is None and item.tags == {}


async def test_applying_saves_the_reviewed_fields_and_keeps_the_old_photo(
    client: AsyncClient, auth_headers, db_session, test_user, lookup_on, photo
):
    item = await _make_item(db_session, test_user, tags={"size": "M"})
    mine, my_hash = item.image_path, item.image_hash
    photo["content_type"] = "image/jpg"

    response = await client.post(
        f"/api/v1/items/{item.id}/lookup/apply",
        json={
            "image_url": IMAGE_URL,
            "item": {
                "name": "Oxford",
                "brand": "Acme",
                "primary_color": "navy",
                "tags": {"material": "cotton", "source_url": PAGE_URL},
            },
        },
        headers=auth_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["name"], body["brand"], body["primary_color"]) == ("Oxford", "Acme", "navy")
    assert body["tags"]["source_url"] == PAGE_URL
    assert body["tags"]["size"] == "M"
    assert [image["image_path"] for image in body["additional_images"]] == [mine]
    assert body["image_path"] != mine

    storage = ImageService()
    assert storage.get_image_path(mine).exists()
    red, green, _ = Image.open(storage.get_image_path(body["image_path"])).getpixel((5, 5))
    assert red > 150 > green
    await db_session.refresh(item)
    assert item.image_hash == my_hash


async def test_fields_can_be_saved_without_a_photo(
    client, auth_headers, db_session, test_user, lookup_on, photo
):
    photo["error"] = AssertionError("no photo was asked for")
    item = await _make_item(db_session, test_user)
    before = item.image_path
    response = await client.post(
        f"/api/v1/items/{item.id}/lookup/apply",
        json={"item": {"brand": "Acme"}},
        headers=auth_headers,
    )
    assert response.json()["brand"] == "Acme"
    assert response.json()["image_path"] == before


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"error": FetchRefusedError("no")}, 502, "FETCH_REFUSED"),
        ({"error": FetchError("no")}, 502, "FETCH_FAILED"),
        ({"content": b"<html>"}, 400, "INVALID_IMAGE"),
        ({"content_type": "text/html"}, 400, "INVALID_IMAGE"),
    ],
)
async def test_a_photo_that_cannot_be_used_saves_nothing(
    client, auth_headers, db_session, test_user, lookup_on, photo, change, status, code
):
    photo.update(change)
    item = await _make_item(db_session, test_user)
    response = await client.post(
        f"/api/v1/items/{item.id}/lookup/apply",
        json={"image_url": IMAGE_URL, "item": {"brand": "Acme"}},
        headers=auth_headers,
    )
    assert (response.status_code, response.json()["error_code"]) == (status, code)
    await db_session.refresh(item)
    assert item.brand is None


async def test_a_refused_field_leaves_no_photo_behind(
    client, auth_headers, db_session, test_user, lookup_on, photo
):
    item = await _make_item(db_session, test_user)
    folder = ImageService().get_image_path(str(test_user.id))
    before = set(folder.iterdir())
    response = await client.post(
        f"/api/v1/items/{item.id}/lookup/apply",
        json={"image_url": IMAGE_URL, "item": {"tags": {"material": "kryptonite"}}},
        headers=auth_headers,
    )
    assert (response.status_code, response.json()["error_code"]) == (422, "INVALID_TAG_VALUE")
    assert set(folder.iterdir()) == before


async def test_a_full_or_busy_item_is_refused(
    client, auth_headers, db_session, test_user, lookup_on, photo
):
    busy = await _make_item(
        db_session,
        test_user,
        status=ItemStatus.processing,
        processing_kind=ProcessingKind.rotate,
    )
    full = await _make_item(db_session, test_user)
    db_session.add_all(
        ItemImage(item_id=full.id, image_path=f"{n}.jpg", position=n)
        for n in range(api.MAX_ADDITIONAL_IMAGES)
    )
    await db_session.commit()
    for item, code in ((busy, "ITEM_BUSY"), (full, "MAX_ADDITIONAL_IMAGES")):
        response = await client.post(
            f"/api/v1/items/{item.id}/lookup/apply",
            json={"image_url": IMAGE_URL, "item": {}},
            headers=auth_headers,
        )
        assert response.json()["error_code"] == code


async def test_another_users_item_is_not_found(client, auth_headers, db_session, lookup_on):
    other = User(id=uuid4(), external_id=str(uuid4()), email="o@example.com", display_name="O")
    db_session.add(other)
    await db_session.flush()
    item = await _make_item(db_session, other)
    for path, body in (("", {}), ("/details", {"url": PAGE_URL}), ("/apply", {"item": {}})):
        response = await client.post(
            f"/api/v1/items/{item.id}/lookup{path}", json=body, headers=auth_headers
        )
        assert response.status_code == 404
    assert (
        await db_session.scalar(select(ClothingItem.brand).where(ClothingItem.id == item.id))
        is None
    )
