import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus

ITEMS = {
    "purple-top": {
        "type": "top",
        "primary_color": "purple",
        "ai_description": "A sleeveless ribbed top that sits off the shoulder.",
    },
    "white-top": {"type": "top", "primary_color": "white", "ai_description": "A plain top."},
    "bra": {"type": "accessories", "subtype": "bra", "brand": "Acme"},
    "sundress": {
        "type": "dress",
        "subtype": "sundress",
        "colors": ["yellow", "green"],
        "pattern": "floral",
        "material": "linen",
        "style": ["bohemian"],
        "formality": "smart-casual",
        "season": ["summer"],
        "tags": {"fit": "relaxed"},
    },
    "tee": {"type": "t-shirt", "name": "Band tee", "notes": "Gift, 100% cotton"},
    "carhartt": {
        "type": "shirt",
        "brand": "Carhartt",
        "primary_color": "pink",
        "season": ["spring"],
        "tags": {"fit": "tailored"},
        "ai_description": "A short-sleeved shirt with tight cuffs.",
    },
    "shorts": {"type": "shorts", "notes": "Wear next season"},
    "blazer": {"type": "blazer", "ai_description": "Suitable for work, tied at the waist."},
    "silk": {"type": "scarf", "name": "İpek eşarp"},
    "silk-described": {"type": "belt", "ai_description": "İnce deri kemer."},
    "polo": {"type": "sweater", "ai_description": "一件polo衫。"},
    "winter-jacket": {"type": "jacket", "name": "Winterjacke"},
    "cap": {"type": "hat", "name": "Cap"},
    "chinese": {"type": "skirt", "ai_description": "一条深红色百褶裙。"},
}


async def _seed(db_session: AsyncSession, user_id) -> dict[str, str]:
    items = {
        key: ClothingItem(
            user_id=user_id, image_path=f"{user_id}/{key}.jpg", status=ItemStatus.ready, **fields
        )
        for key, fields in ITEMS.items()
    }
    db_session.add_all(items.values())
    await db_session.commit()
    return {str(item.id): key for key, item in items.items()}


async def _found(client, auth_headers, keys_by_id, search):
    response = await client.get("/api/v1/items", params={"search": search}, headers=auth_headers)
    assert response.status_code == 200
    return {keys_by_id[item["id"]] for item in response.json()["items"]}


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        pytest.param("purple sleeveless tops", {"purple-top"}, id="words-across-fields"),
        pytest.param("TOPS purple", {"purple-top"}, id="any-order"),
        pytest.param("off-the-shoulder tops", {"purple-top"}, id="hyphens-match-spaces"),
        pytest.param("purple dress", set(), id="every-word-must-match"),
        pytest.param("BRA", {"bra"}, id="subtype-any-case"),
        pytest.param("yellow", {"sundress"}, id="secondary-colour"),
        pytest.param("floral", {"sundress"}, id="pattern"),
        pytest.param("linen", {"sundress"}, id="material"),
        pytest.param("bohemian", {"sundress"}, id="style"),
        pytest.param("smart casual", {"sundress"}, id="formality"),
        pytest.param("summer dresses", {"sundress"}, id="season-and-es-plural"),
        pytest.param("relaxed", {"sundress"}, id="fit"),
        pytest.param("hat", {"cap"}, id="not-inside-a-description-word"),
        pytest.param("sleev", {"purple-top", "carhartt"}, id="start-of-a-description-word"),
        pytest.param("红色", {"chinese"}, id="description-without-spaces"),
        pytest.param("jacke", {"winter-jacket"}, id="inside-a-name"),
        pytest.param("t-shirt", {"tee"}, id="type"),
        pytest.param("t-shirts", {"tee"}, id="plural-type"),
        pytest.param("shorts", {"shorts"}, id="type-that-is-already-plural"),
        pytest.param("tights", set(), id="type-nobody-owns"),
        pytest.param("asos", set(), id="brand-ending-in-s-not-inside-a-note"),
        pytest.param("suit", set(), id="type-not-the-start-of-another-word"),
        pytest.param("tie", set(), id="short-type-not-the-start-of-another-word"),
        pytest.param("shirts", {"tee", "carhartt"}, id="plural-of-a-type"),
        pytest.param("red", set(), id="not-inside-a-fit"),
        pytest.param("ring", set(), id="not-inside-a-season"),
        pytest.param("ink", set(), id="not-inside-a-colour"),
        pytest.param("ipek", {"silk"}, id="turkish-capital-in-a-name"),
        pytest.param("ince", {"silk-described"}, id="turkish-capital-in-a-description"),
        pytest.param("polo", {"polo"}, id="latin-word-inside-chinese"),
        pytest.param("acme", {"bra"}, id="brand"),
        pytest.param("gift", {"tee"}, id="notes"),
        pytest.param("%", {"tee"}, id="percent-is-literal"),
        pytest.param("_", set(), id="underscore-is-literal"),
        pytest.param("(.*", set(), id="regex-is-literal"),
        pytest.param("  ", set(ITEMS), id="blank-lists-everything"),
    ],
)
async def test_search_finds_items_by_every_typed_word(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers, search, expected
):
    keys_by_id = await _seed(db_session, test_user.id)

    assert await _found(client, auth_headers, keys_by_id, search) == expected


async def test_select_all_acts_on_the_items_the_search_lists(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
):
    keys_by_id = await _seed(db_session, test_user.id)

    response = await client.post(
        "/api/v1/items/bulk/delete",
        json={"select_all": True, "filters": {"search": "purple tops"}},
        headers=auth_headers,
    )

    assert response.status_code == 200
    remaining = await db_session.scalars(
        select(ClothingItem.id).where(ClothingItem.user_id == test_user.id)
    )
    assert {keys_by_id[str(item_id)] for item_id in remaining} == set(ITEMS) - {"purple-top"}
