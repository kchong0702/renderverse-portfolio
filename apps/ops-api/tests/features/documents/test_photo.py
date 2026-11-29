from hashlib import sha256
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

from sqlalchemy import select

from src.features.documents.models import Document
from src.features.files.models import Asset
from tests.conftest import PREFIX
from tests.features.documents.test_router import RESUME, _create

DOCUMENTS = f"{PREFIX}/documents"


def _upload(content: bytes, media_type: str = "image/png") -> dict:
    return {
        "sha256": sha256(content).hexdigest(),
        "media_type": media_type,
        "size": len(content),
        "filename": "me.png",
    }


async def _set_photo(client, document_id: str, content: bytes):
    """Upload the photo as the editor does and make it the document's"""
    upload = _upload(content)
    target = (await client.post(f"{DOCUMENTS}/photo/uploads", json=upload)).json()
    put = await client.put(target["url"], content=content, headers=target["headers"])
    assert put.status_code == 204, put.text
    return await client.put(f"{DOCUMENTS}/{document_id}/photo", json=upload)


def _photo(document: dict) -> str | None:
    return next(
        (
            block["file"]
            for block in document["body"]["content"]["blocks"]
            if block["kind"] == "photo"
        ),
        None,
    )


async def test_a_photo_set_in_one_document_shows_in_every_document_with_one(
    app, client
):
    first = await _create(client)
    second = await _create(client, title="Backend résumé")

    added = await _set_photo(client, first["id"], b"photo-1")
    assert added.status_code == 200, added.text
    assert _photo(added.json()) == sha256(b"photo-1").hexdigest()
    assert added.json()["body"]["content"]["blocks"][0]["kind"] == "photo"
    assert _photo((await client.get(f"{DOCUMENTS}/{second['id']}")).json()) is None

    await _set_photo(client, second["id"], b"photo-2")

    new = sha256(b"photo-2").hexdigest()
    for document in (first, second):
        read = (await client.get(f"{DOCUMENTS}/{document['id']}")).json()
        assert _photo(read) == new
        assert list(read["body"]["assets"]) == [new]
    async with app.state.session_factory() as session:
        stored = await session.get_one(Document, UUID(first["id"]))
        old = await session.scalar(
            select(Asset).where(Asset.sha256 == sha256(b"photo-1").hexdigest())
        )
    assert stored.body.assets[new].uri is None
    assert old is not None and old.deleted_at is not None


async def test_a_handed_out_photo_url_is_signed_and_serves_the_photo(client, artifact):
    document = await _create(client)
    me = (await client.get(f"{PREFIX}/me")).json()
    read = (await _set_photo(client, document["id"], b"photo")).json()
    file = _photo(read)

    uri = read["body"]["assets"][file]["uri"]
    served = await client.get(uri)
    forged = await client.get(uri.replace("signature=", "signature=0"))
    await client.get(f"{DOCUMENTS}/{document['id']}/render")

    assert urlsplit(uri).path == f"/ops-api/v1/files/{me['id']}/{file}"
    assert set(parse_qs(urlsplit(uri).query)) == {"expires", "signature"}
    assert (served.content, served.headers["content-type"]) == (b"photo", "image/png")
    assert forged.status_code == 404
    rendered = artifact.rendered[-1]["document"]["assets"][file]["uri"]
    assert urlsplit(rendered).path == urlsplit(uri).path


async def test_a_photo_must_be_an_uploaded_image_up_to_10_mb(client):
    document = await _create(client)

    early = await client.put(
        f"{DOCUMENTS}/{document['id']}/photo", json=_upload(b"photo")
    )
    video = await client.post(
        f"{DOCUMENTS}/photo/uploads", json=_upload(b"clip", "video/mp4")
    )
    large = await client.post(
        f"{DOCUMENTS}/photo/uploads",
        json={**_upload(b"photo"), "size": 10 * 1024 * 1024 + 1},
    )

    assert early.status_code == 409
    assert early.json() == {"detail": "The photo has not been uploaded"}
    assert video.status_code == 422
    assert large.status_code == 422


async def test_a_restored_version_and_a_new_document_show_the_current_photo(client):
    document = await _create(client)
    [version] = (await client.get(f"{DOCUMENTS}/{document['id']}/versions")).json()
    await _set_photo(client, document["id"], b"photo-1")
    keep = await client.post(f"{DOCUMENTS}/{document['id']}/versions", json={})
    await _set_photo(client, document["id"], b"photo-2")

    restored = await client.post(
        f"{DOCUMENTS}/{document['id']}/versions/{keep.json()['id']}/restore"
    )
    copied = await _create(client, body=restored.json()["body"])
    without = await client.post(
        f"{DOCUMENTS}/{document['id']}/versions/{version['id']}/restore"
    )

    assert _photo(restored.json()) == sha256(b"photo-2").hexdigest()
    assert _photo(copied) == sha256(b"photo-2").hexdigest()
    assert _photo(without.json()) is None


async def test_files_need_a_session_to_take_an_upload(auth_client):
    signed_out = await auth_client.put(
        f"{PREFIX}/files/{uuid4()}/{sha256(b'photo').hexdigest()}",
        content=b"photo",
        headers={"Content-Type": "image/png"},
    )

    assert signed_out.status_code == 401


async def test_files_take_uploads_only_under_the_users_own_key(client):
    sha = sha256(b"photo").hexdigest()

    theirs = await client.put(
        f"{PREFIX}/files/{uuid4()}/{sha}",
        content=b"photo",
        headers={"Content-Type": "image/png"},
    )
    unsigned = await client.get(
        f"{PREFIX}/files/{uuid4()}/{sha}", params={"expires": 1, "signature": "x"}
    )

    assert theirs.status_code == 404
    assert unsigned.status_code == 404


async def test_a_document_body_sent_back_drops_its_signed_urls(app, client):
    document = await _create(client)
    read = (await _set_photo(client, document["id"], b"photo")).json()
    assert read["body"]["assets"][_photo(read)]["uri"]

    copy = await _create(client, body={**RESUME, **read["body"]})

    async with app.state.session_factory() as session:
        stored = await session.get_one(Document, UUID(copy["id"]))
    assert {asset.uri for asset in stored.body.assets.values()} == {None}
