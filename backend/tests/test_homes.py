from datetime import UTC, datetime
from uuid import uuid4

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ClothingItem, Home, User
from app.models.item import ItemStatus
from app.schemas.item import ItemCreate
from app.schemas.user import UserSyncRequest
from app.services import home_service
from app.services.item_service import ItemService
from app.services.pairing_service import PairingService
from app.services.recommendation_service import RecommendationService
from app.services.user_service import UserService
from tests.migration_helpers import migration_downgrade

BEFORE_HOMES = "c6d1e9f3a7b2"
CITY = {"location_lat": "35.0", "location_lon": "135.0", "timezone": "Asia/Tokyo"}
COAST = {"location_lat": "28.0", "location_lon": "-15.5", "timezone": "Atlantic/Canary"}


def _item(user: User, home_id=None, **fields) -> ClothingItem:
    return ClothingItem(
        user_id=user.id,
        type=fields.pop("type", "shirt"),
        image_path="test/a.jpg",
        status=ItemStatus.ready,
        home_id=home_id,
        **fields,
    )


async def _create(client: AsyncClient, headers, name: str, **place) -> dict:
    response = await client.post("/api/v1/homes", json={"name": name, **place}, headers=headers)
    assert response.status_code == 201, response.text
    return next(h for h in response.json() if h["name"] == name)


@pytest.fixture
async def city(client: AsyncClient, auth_headers, db_session: AsyncSession) -> dict:
    home = await _create(client, auth_headers, "City flat", **CITY)
    # The client fixture never commits, and homes made in one transaction share a created_at.
    await db_session.commit()
    return home


@pytest.fixture
async def coast(client: AsyncClient, auth_headers, db_session: AsyncSession, city) -> dict:
    home = await _create(client, auth_headers, "Beach house", **COAST)
    await db_session.commit()
    return home


async def _other_users_home(db_session: AsyncSession) -> Home:
    other = User(email=f"{uuid4()}@example.com", display_name="Other")
    db_session.add(other)
    await db_session.flush()
    home = Home(user_id=other.id, name="Theirs")
    db_session.add(home)
    await db_session.commit()
    return home


async def test_a_new_account_starts_in_a_home_of_its_own(db_session: AsyncSession):
    subject = f"new-{uuid4()}"
    signed_in = await UserService(db_session).sync_from_oidc(
        UserSyncRequest(external_id=subject, email=f"{subject}@example.com", display_name="New"),
        provider="oidc",
        email_verified=True,
    )
    user = signed_in[0]

    home = await db_session.get(Home, user.current_home_id)
    assert (home.user_id, home.name, home.timezone) == (user.id, None, "UTC")


async def test_the_first_home_becomes_current_and_a_second_does_not(
    client: AsyncClient, auth_headers, city, coast
):
    homes = (await client.get("/api/v1/homes", headers=auth_headers)).json()

    assert [(h["name"], h["is_current"]) for h in homes] == [
        ("City flat", True),
        ("Beach house", False),
    ]


async def test_choosing_a_home_changes_the_location_and_timezone_in_use(
    client: AsyncClient, auth_headers, coast
):
    response = await client.post(f"/api/v1/homes/{coast['id']}/select", headers=auth_headers)
    profile = (await client.get("/api/v1/users/me", headers=auth_headers)).json()

    assert [h["name"] for h in response.json() if h["is_current"]] == ["Beach house"]
    assert (profile["current_home_id"], profile["timezone"]) == (coast["id"], "Atlantic/Canary")
    assert (profile["location_lat"], profile["location_lon"]) == (28.0, -15.5)


async def test_a_location_saved_on_the_profile_belongs_to_the_current_home(
    client: AsyncClient, auth_headers, city, coast
):
    saved = await client.patch(
        "/api/v1/users/me",
        json={"location_lat": 43.0, "location_lon": 141.0, "location_name": "Sample City"},
        headers=auth_headers,
    )
    homes = (await client.get("/api/v1/homes", headers=auth_headers)).json()

    assert saved.status_code == 200, saved.text
    assert homes[0]["location_name"] == "Sample City"
    assert float(homes[0]["location_lat"]) == 43.0
    assert float(homes[1]["location_lat"]) == 28.0


async def test_editing_the_current_home_updates_the_profile_but_another_home_does_not(
    client: AsyncClient, auth_headers, city, coast
):
    for home, zone in ((city, "Europe/London"), (coast, "Europe/Paris")):
        response = await client.patch(
            f"/api/v1/homes/{home['id']}", json={"timezone": zone}, headers=auth_headers
        )
        assert response.status_code == 200

    profile = (await client.get("/api/v1/users/me", headers=auth_headers)).json()
    assert profile["timezone"] == "Europe/London"


@pytest.mark.parametrize(
    "body",
    [
        {"name": "  "},
        {"name": "Loft", "location_lat": 10},
        {"name": "Loft", "location_lat": 95, "location_lon": 0},
        {"name": "Loft", "timezone": "Mars/Olympus"},
        {"name": "Loft\nX"},
    ],
)
async def test_invalid_homes_are_refused(client: AsyncClient, auth_headers, body):
    response = await client.post("/api/v1/homes", json=body, headers=auth_headers)

    assert response.status_code == 422


async def test_the_number_of_homes_is_capped(
    client: AsyncClient, auth_headers, city, coast, monkeypatch
):
    monkeypatch.setattr(home_service, "MAX_HOMES", 2)

    response = await client.post("/api/v1/homes", json={"name": "Third"}, headers=auth_headers)

    assert response.status_code == 400
    assert response.json()["error_code"] == "HOME_LIMIT_REACHED"


async def test_another_users_home_cannot_be_reached(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User, city
):
    theirs = await _other_users_home(db_session)
    item = _item(test_user)
    db_session.add(item)
    await db_session.commit()
    base = f"/api/v1/homes/{theirs.id}"

    responses = [
        await client.patch(base, json={"name": "Mine"}, headers=auth_headers),
        await client.post(f"{base}/select", headers=auth_headers),
        await client.delete(base, headers=auth_headers),
        await client.post(f"{base}/closets", json={"name": "Mine"}, headers=auth_headers),
        await client.delete(
            f"/api/v1/homes/{city['id']}?move_items_to={theirs.id}", headers=auth_headers
        ),
        await client.post(
            "/api/v1/items/bulk/move",
            json={"item_ids": [str(item.id)], "home_id": str(theirs.id)},
            headers=auth_headers,
        ),
    ]

    # The city home is the only one, so deleting it is refused before its target is looked at.
    assert [r.status_code for r in responses] == [404, 404, 404, 404, 409, 404]


async def test_new_items_belong_to_the_current_home(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User, coast
):
    await client.post(f"/api/v1/homes/{coast['id']}/select", headers=auth_headers)

    item = await ItemService(db_session).create(
        test_user.id, ItemCreate(type="shirt"), {"image_path": "test/a.jpg"}
    )

    assert str(item.home_id) == coast["id"]


async def test_items_can_be_moved_filtered_and_counted_by_home_and_closet(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User, city, coast
):
    items = [_item(test_user, home_id=city["id"], name=f"item {n}") for n in range(3)]
    db_session.add_all(items)
    await db_session.commit()
    homes = (
        await client.post(
            f"/api/v1/homes/{coast['id']}/closets", json={"name": "Hall"}, headers=auth_headers
        )
    ).json()
    closet = homes[1]["closets"][0]

    moved = await client.post(
        "/api/v1/items/bulk/move",
        json={
            "select_all": True,
            "excluded_ids": [str(items[0].id)],
            "filters": {"home_id": city["id"]},
            "home_id": coast["id"],
            "closet_id": closet["id"],
        },
        headers=auth_headers,
    )
    assert moved.status_code == 200, moved.text
    assert (moved.json()["moved"], moved.json()["failed"]) == (2, 0)

    async def names(**params) -> set[str]:
        response = await client.get("/api/v1/items", params=params, headers=auth_headers)
        return {i["name"] for i in response.json()["items"]}

    assert await names(home_id=city["id"]) == {"item 0"}
    assert await names(home_id=coast["id"]) == {"item 1", "item 2"}
    assert await names(closet_id=closet["id"]) == {"item 1", "item 2"}
    homes = (await client.get("/api/v1/homes", headers=auth_headers)).json()
    assert [h["item_count"] for h in homes] == [1, 2]
    assert homes[1]["closets"][0]["item_count"] == 2


async def test_a_closet_of_another_home_is_refused(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User, city, coast
):
    item = _item(test_user, home_id=city["id"])
    db_session.add(item)
    await db_session.commit()
    homes = (
        await client.post(
            f"/api/v1/homes/{coast['id']}/closets", json={"name": "Hall"}, headers=auth_headers
        )
    ).json()

    response = await client.post(
        "/api/v1/items/bulk/move",
        json={
            "item_ids": [str(item.id)],
            "home_id": city["id"],
            "closet_id": homes[1]["closets"][0]["id"],
        },
        headers=auth_headers,
    )

    assert response.status_code == 404
    assert response.json()["error_code"] == "CLOSET_NOT_FOUND"


async def test_closets_are_renamed_and_deleting_one_keeps_its_items(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User, city
):
    base = f"/api/v1/homes/{city['id']}/closets"
    homes = (await client.post(base, json={"name": "Hall"}, headers=auth_headers)).json()
    closet = homes[0]["closets"][0]
    item = _item(test_user, home_id=city["id"], closet_id=closet["id"])
    db_session.add(item)
    await db_session.commit()

    renamed = await client.patch(
        f"{base}/{closet['id']}", json={"name": "Loft"}, headers=auth_headers
    )
    deleted = await client.delete(f"{base}/{closet['id']}", headers=auth_headers)

    assert renamed.json()[0]["closets"][0]["name"] == "Loft"
    assert deleted.json()[0]["closets"] == []
    await db_session.commit()
    await db_session.refresh(item)
    assert (str(item.home_id), item.closet_id) == (city["id"], None)


async def test_deleting_the_current_home_moves_its_items_and_switches(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User, city, coast
):
    item = _item(test_user, home_id=city["id"])
    db_session.add(item)
    await db_session.commit()

    response = await client.delete(f"/api/v1/homes/{city['id']}", headers=auth_headers)
    last = await client.delete(f"/api/v1/homes/{coast['id']}", headers=auth_headers)
    profile = (await client.get("/api/v1/users/me", headers=auth_headers)).json()

    assert [(h["name"], h["is_current"], h["item_count"]) for h in response.json()] == [
        ("Beach house", True, 1)
    ]
    assert profile["timezone"] == "Atlantic/Canary"
    assert last.status_code == 409
    assert last.json()["error_code"] == "LAST_HOME"


async def test_only_items_at_the_current_home_are_suggested(
    db_session: AsyncSession, test_user: User, city, coast
):
    here = _item(test_user, home_id=city["id"])
    there = _item(test_user, home_id=coast["id"])
    unsorted = _item(test_user)
    db_session.add_all([here, there, unsorted])
    await db_session.commit()
    await db_session.refresh(test_user)

    candidates = await RecommendationService(db_session).get_candidate_items(
        test_user, None, "casual", None, []
    )
    partners = await PairingService(db_session).get_available_items(
        test_user, there.id, home_id=there.home_id
    )

    assert {i.id for i in candidates} == {here.id, unsorted.id}
    assert {i.id for i in partners} == {unsorted.id}


async def test_too_few_items_here_says_so_when_there_are_items_elsewhere(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User, city, coast
):
    db_session.add_all([_item(test_user, home_id=coast["id"]) for _ in range(3)])
    await db_session.commit()

    response = await client.post(
        "/api/v1/outfits/suggest",
        json={"occasion": "casual", "weather_override": {"temperature": 20, "feels_like": 20}},
        headers=auth_headers,
    )

    assert response.status_code == 400, response.text
    assert response.json()["error_code"] == "INSUFFICIENT_ITEMS_AT_HOME"


async def test_the_migration_gives_every_user_one_home_with_their_location_and_items(
    db_session: AsyncSession, test_user: User
):
    user_id = test_user.id
    item = _item(test_user, updated_at=datetime(2020, 1, 1, tzinfo=UTC))
    db_session.add(item)
    await db_session.flush()
    item_id = item.id
    async with migration_downgrade(db_session, BEFORE_HOMES):
        await db_session.execute(
            sa.text(
                "UPDATE users SET location_lat = 28, location_lon = -15.5,"
                " location_name = 'Sample Town', timezone = 'Atlantic/Canary' WHERE id = :id"
            ),
            {"id": user_id},
        )
        await db_session.commit()

    db_session.expire_all()
    homes = (await db_session.execute(sa.select(Home).where(Home.user_id == user_id))).scalars()
    (home,) = homes.all()
    user = await db_session.get(User, user_id)
    item = await db_session.get(ClothingItem, item_id)
    assert (home.name, home.location_name, home.timezone) == (
        None,
        "Sample Town",
        "Atlantic/Canary",
    )
    assert float(home.location_lat) == 28.0
    assert (user.current_home_id, item.home_id, item.closet_id) == (home.id, home.id, None)
    # The backfill is not an edit.
    assert item.updated_at.year == 2020
