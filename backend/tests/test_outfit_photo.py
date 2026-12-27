import asyncio
from io import BytesIO
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus
from app.models.outfit import Outfit, OutfitSource
from app.models.user import User
from app.services.image_service import ImageService
from app.services.studio_service import StudioService
from tests.image_helpers import stored_image_file

RED = (220, 30, 20)
BLUE = (20, 40, 220)


def _jpeg(color=RED, size=(600, 800)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


async def _outfit(db_session: AsyncSession, user: User) -> Outfit:
    item = ClothingItem(
        id=uuid4(),
        user_id=user.id,
        type="jeans",
        image_path=f"test/{uuid4()}.jpg",
        status=ItemStatus.ready,
    )
    db_session.add(item)
    await db_session.commit()
    outfit = await StudioService(db_session).create_from_scratch(
        user=user,
        item_ids=[item.id],
        occasion="casual",
        name="Brooklyn",
        scheduled_for=None,
        mark_worn=False,
        source_item_id=None,
    )
    await db_session.commit()
    return outfit


KINDS = pytest.mark.parametrize("kind", ["look", "worn"])
PREFIX = {"look": "photo", "worn": "worn_photo"}


async def _upload(client: AsyncClient, headers, outfit_id, kind="look", color=RED):
    return await client.put(
        f"/api/v1/outfits/{outfit_id}/photos/{kind}",
        files={"photo": ("look.jpg", _jpeg(color), "image/jpeg")},
        headers=headers,
    )


def _files(outfit: Outfit, kind="look") -> list:
    prefix = PREFIX[kind]
    return [
        stored_image_file(getattr(outfit, prefix + suffix))
        for suffix in ("_path", "_medium_path", "_thumbnail_path")
    ]


@KINDS
@pytest.mark.asyncio
async def test_an_outfit_keeps_the_photo_it_is_given(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User, kind
):
    outfit = await _outfit(db_session, test_user)

    response = await _upload(client, auth_headers, outfit.id, kind)

    assert response.status_code == 200
    data = response.json()
    prefix = PREFIX[kind]
    for key in (f"{prefix}_url", f"{prefix}_medium_url", f"{prefix}_thumbnail_url"):
        assert urlparse(data[key]).query, key
    other = PREFIX["worn" if kind == "look" else "look"]
    assert data[f"{other}_url"] is None
    await db_session.refresh(outfit)
    assert all(path.exists() for path in _files(outfit, kind))

    fetched = await client.get(f"/api/v1/outfits/{outfit.id}", headers=auth_headers)
    assert fetched.json()[f"{prefix}_url"] is not None


@pytest.mark.asyncio
async def test_a_new_photo_replaces_the_old_one_and_its_files(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
):
    outfit = await _outfit(db_session, test_user)
    await _upload(client, auth_headers, outfit.id)
    await db_session.refresh(outfit)
    old = _files(outfit)

    response = await _upload(client, auth_headers, outfit.id, color=BLUE)

    assert response.status_code == 200
    await db_session.refresh(outfit)
    assert not any(path.exists() for path in old)
    assert all(path.exists() for path in _files(outfit))


@pytest.mark.asyncio
async def test_removing_one_photo_deletes_its_files_and_keeps_the_other(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
):
    outfit = await _outfit(db_session, test_user)
    await _upload(client, auth_headers, outfit.id, "look")
    await _upload(client, auth_headers, outfit.id, "worn", color=BLUE)
    await db_session.refresh(outfit)
    look, worn = _files(outfit, "look"), _files(outfit, "worn")

    response = await client.delete(f"/api/v1/outfits/{outfit.id}/photos/worn", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["worn_photo_url"] is None
    assert response.json()["photo_url"] is not None
    assert not any(path.exists() for path in worn)
    assert all(path.exists() for path in look)


@pytest.mark.asyncio
async def test_deleting_an_outfit_deletes_its_photos(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
):
    outfit = await _outfit(db_session, test_user)
    await _upload(client, auth_headers, outfit.id, "look")
    await _upload(client, auth_headers, outfit.id, "worn", color=BLUE)
    await db_session.refresh(outfit)
    files = _files(outfit, "look") + _files(outfit, "worn")

    response = await client.delete(f"/api/v1/outfits/{outfit.id}", headers=auth_headers)

    assert response.status_code == 204
    assert not any(path.exists() for path in files)


@pytest.mark.asyncio
async def test_bulk_deleting_outfits_deletes_their_photos(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
):
    outfit = await _outfit(db_session, test_user)
    await _upload(client, auth_headers, outfit.id)
    await db_session.refresh(outfit)
    files = _files(outfit)

    response = await client.post(
        "/api/v1/outfits/bulk/delete", json={"outfit_ids": [str(outfit.id)]}, headers=auth_headers
    )

    assert response.status_code == 200
    assert response.json()["deleted"] == 1
    assert not any(path.exists() for path in files)


@pytest.mark.asyncio
async def test_a_file_that_is_not_an_image_is_refused(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
):
    outfit = await _outfit(db_session, test_user)

    response = await client.put(
        f"/api/v1/outfits/{outfit.id}/photos/look",
        files={"photo": ("notes.txt", b"not an image", "text/plain")},
        headers=auth_headers,
    )

    assert response.status_code == 400
    await db_session.refresh(outfit)
    assert outfit.photo_path is None


@pytest.mark.asyncio
async def test_the_photo_of_someone_elses_outfit_cannot_be_changed(
    client: AsyncClient, auth_headers, db_session: AsyncSession
):
    uid = uuid4()
    other = User(
        id=uid,
        external_id=f"photo-{uid}",
        email=f"photo-{uid}@example.com",
        display_name="Someone Else",
        is_active=True,
    )
    db_session.add(other)
    await db_session.commit()
    outfit = await _outfit(db_session, other)

    upload = await _upload(client, auth_headers, outfit.id)
    removal = await client.delete(f"/api/v1/outfits/{outfit.id}/photos/look", headers=auth_headers)

    assert upload.status_code == 404
    assert removal.status_code == 404
    await db_session.refresh(outfit)
    assert outfit.photo_path is None


@pytest.mark.asyncio
async def test_a_worn_outfit_can_be_given_the_photo_taken_wearing_it(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
):
    outfit = await _outfit(db_session, test_user)
    worn = await client.post(
        f"/api/v1/outfits/{outfit.id}/wear-today", json={}, headers=auth_headers
    )
    assert worn.status_code == 200

    response = await _upload(client, auth_headers, worn.json()["id"], "worn")

    assert response.status_code == 200
    assert response.json()["worn_photo_url"] is not None


@pytest.mark.asyncio
async def test_an_unknown_kind_of_photo_is_refused(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
):
    outfit = await _outfit(db_session, test_user)

    response = await _upload(client, auth_headers, outfit.id, "selfie")

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_deleting_a_pairing_deletes_its_photos(
    client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
):
    outfit = await _outfit(db_session, test_user)
    outfit.source = OutfitSource.pairing
    await db_session.commit()
    await _upload(client, auth_headers, outfit.id, "look")
    await _upload(client, auth_headers, outfit.id, "worn", color=BLUE)
    await db_session.refresh(outfit)
    files = _files(outfit, "look") + _files(outfit, "worn")
    assert all(path.exists() for path in files)

    response = await client.delete(f"/api/v1/pairings/{outfit.id}", headers=auth_headers)

    assert response.status_code == 204
    assert not any(path.exists() for path in files)


@pytest.mark.parametrize(
    ("method", "path", "source"),
    [
        ("DELETE", "/api/v1/outfits/{id}", OutfitSource.manual),
        ("DELETE", "/api/v1/pairings/{id}", OutfitSource.pairing),
        ("POST", "/api/v1/outfits/bulk/delete", OutfitSource.manual),
    ],
)
@pytest.mark.asyncio
async def test_a_photo_uploaded_while_the_outfit_is_being_deleted_is_deleted_too(
    client: AsyncClient,
    auth_headers,
    db_session: AsyncSession,
    session_maker,
    test_user: User,
    method,
    path,
    source,
):
    outfit = await _outfit(db_session, test_user)
    outfit.source = source
    await db_session.commit()
    outfit_id, user_id = outfit.id, test_user.id
    db_session.expunge_all()

    async with session_maker() as uploading:
        locked = await uploading.get(Outfit, outfit_id, with_for_update=True)
        stored = await ImageService().process_and_store(user_id, _jpeg(), "look.jpg")
        locked.photo_path = stored["image_path"]
        locked.photo_medium_path = stored["medium_path"]
        locked.photo_thumbnail_path = stored["thumbnail_path"]
        await uploading.flush()
        body = {"json": {"outfit_ids": [str(outfit_id)]}} if method == "POST" else {}
        deleting = asyncio.create_task(
            client.request(method, path.format(id=outfit_id), headers=auth_headers, **body)
        )
        await asyncio.sleep(0.5)
        assert not deleting.done()
        await uploading.commit()
    response = await deleting

    assert response.status_code in (200, 204)
    assert not any(path.exists() for path in _files(locked))
