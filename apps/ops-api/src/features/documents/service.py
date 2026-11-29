from __future__ import annotations

from base64 import b64encode
from collections.abc import Sequence
from hashlib import sha256
from uuid import UUID, uuid4

from document_schema import (
    AnyDocument,
    AnyEdit,
    Changeset,
    ChangesetStatus,
    DocumentKind,
    TemplateSpec,
    apply_edits,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.adapters.storage import Storage, UploadTarget
from src.clients.artifact import ArtifactClient, Render
from src.core.config import DocumentsSettings
from src.core.exceptions import Conflict, InvalidInput, NotFound
from src.db.base import utcnow
from src.features.documents.models import (
    Document,
    DocumentChangeset,
    DocumentVersion,
)
from src.features.documents.repository import DocumentRepository
from src.features.documents.schemas import (
    ChangesetDecision,
    ChangesetRead,
    DocumentCreate,
    DocumentEdits,
    DocumentRead,
    DocumentSummary,
    DocumentUpdate,
    LineRead,
    PhotoUpload,
    VersionCreate,
    VersionRead,
)
from src.features.files.enums import MediaType
from src.features.files.models import Asset
from src.features.files.repository import FileRepository
from src.features.profile.models import Profile
from src.features.profile.repository import ProfileRepository


def _pending(changesets: Sequence[DocumentChangeset]) -> int:
    """How many of these changesets wait for the user's answer"""
    return sum(row.status is ChangesetStatus.PENDING for row in changesets)


def _waiting(changesets: Sequence[DocumentChangeset]) -> DocumentChangeset | None:
    """The changeset still waiting for the user's answer, if any"""
    return next(
        (row for row in changesets if row.status is ChangesetStatus.PENDING),
        None,
    )


def _applied(body: AnyDocument, edits: Sequence[AnyEdit]) -> AnyDocument | None:
    """The body with the edits applied; None when they no longer fit it"""
    try:
        return apply_edits(body, edits)
    except ValueError:
        return None


def _summary(document: Document, pending_changesets: int) -> DocumentSummary:
    """The document as the list shows it"""
    return DocumentSummary(
        id=document.id,
        kind=document.kind,
        title=document.title,
        master=document.master,
        pending_changesets=pending_changesets,
        updated_at=document.updated_at,
    )


def _prepare_for_storage(body: AnyDocument, photo: Asset | None) -> AnyDocument:
    """The body ready to store: no asset URIs, and its photo blocks showing the
    user's photo when they have one"""
    data = body.model_dump(mode="json", exclude={"assets": {"__all__": {"uri"}}})
    blocks = data["content"]["blocks"]
    shown = {block["file"] for block in blocks if block["kind"] == "photo"}
    if photo is not None and shown:
        for block in blocks:
            if block["kind"] == "photo":
                block["file"] = photo.sha256
        data["assets"] = {
            file: asset for file, asset in data["assets"].items() if file not in shown
        } | {photo.sha256: {"media_type": photo.media_type}}
    return type(body).model_validate(data)


def signed(body: AnyDocument, user_id: UUID, storage: Storage) -> AnyDocument:
    """The body with a short-lived download URL signed into each asset"""
    return body.model_copy(
        update={
            "assets": {
                file: asset.model_copy(
                    update={"uri": storage.download_url(f"{user_id}/{file}")}
                )
                for file, asset in body.assets.items()
            }
        }
    )


async def load_document(
    repository: DocumentRepository, user_id: UUID, document_id: UUID
) -> Document:
    """The user's document, or NotFound"""
    document = await repository.get_owned(Document, user_id, document_id)
    if document is None:
        raise NotFound("No such document")
    return document


async def propose(
    repository: DocumentRepository, document: Document, changeset: Changeset
) -> DocumentChangeset:
    """Store an agent's changeset for the user to accept or reject, adding its edits to
    the one still pending; it must be pending and its edits fit the current draft"""
    if changeset.status is not ChangesetStatus.PENDING:
        raise InvalidInput("A new changeset must be pending")
    pending = _waiting(await repository.list_changesets([document.id]))
    edits = [*(pending.edits if pending else []), *changeset.edits]
    try:
        apply_edits(document.body, edits)
    except ValueError as error:
        raise InvalidInput(str(error)) from error
    if pending:
        pending.edits = edits
        pending.reason = changeset.reason
        await repository.flush()
        return pending
    return await repository.create(
        DocumentChangeset(
            user_id=document.user_id,
            document_id=document.id,
            key=changeset.id,
            agent=changeset.agent,
            reason=changeset.reason,
            edits=changeset.edits,
        )
    )


class DocumentService:
    def __init__(
        self,
        session: AsyncSession,
        artifact: ArtifactClient,
        storage: Storage,
        limits: DocumentsSettings,
    ):
        """Hold the session, its repository, artifact-service, the storage that
        keeps photos and the documents limit"""
        self._session = session
        self._repository = DocumentRepository(session)
        self._artifact = artifact
        self._storage = storage
        self._limits = limits

    async def _photo(self, user_id: UUID) -> Asset | None:
        """The user's résumé photo, if they have one"""
        profile = await ProfileRepository(self._session).get_profile(user_id)
        if profile is None or profile.photo_id is None:
            return None
        return await self._session.get_one(Asset, profile.photo_id)

    async def _use_photo(self, user_id: UUID, upload: PhotoUpload) -> None:
        """Make a stored file the user's résumé photo and show it in every document,
        soft-deleting the photo it replaces unless a project shows it"""
        files = FileRepository(self._session)
        photo = await files.get_asset(user_id, upload.sha256)
        if photo is None:
            photo = await files.create(Asset(user_id=user_id, **upload.model_dump()))
        photo.media_type = upload.media_type
        photo.deleted_at = None
        profiles = ProfileRepository(self._session)
        profile = await profiles.get_or_create(Profile, user_id)
        previous = profile.photo_id
        if (
            previous
            and previous != photo.id
            and not await profiles.has_project_media(previous)
        ):
            (await self._session.get_one(Asset, previous)).deleted_at = utcnow()
        profile.photo_id = photo.id
        for document in await self._repository.list_documents(user_id):
            document.body = _prepare_for_storage(document.body, photo)

    async def _make_room(self, user_id: UUID, kind: DocumentKind) -> None:
        """Conflict when the user already keeps the most documents of this kind"""
        kept = sum(
            d.kind is kind for d in await self._repository.list_documents(user_id)
        )
        if kept >= self._limits.max_per_kind:
            raise Conflict(
                f"You already keep {kept} {kind.value.replace('_', ' ')} documents."
                " Delete one to add another."
            )

    async def documents(self, user_id: UUID) -> list[DocumentSummary]:
        """Every résumé, CV and cover letter, with its count of edits to review"""
        documents = await self._repository.list_documents(user_id)
        changesets = await self._repository.list_changesets([d.id for d in documents])
        return [
            _summary(d, _pending([c for c in changesets if c.document_id == d.id]))
            for d in documents
        ]

    async def get(self, user_id: UUID, document_id: UUID) -> DocumentRead:
        """One document with its current draft"""
        return await self._read(
            await load_document(self._repository, user_id, document_id)
        )

    async def require(self, user_id: UUID, document_id: UUID) -> None:
        """NotFound unless the user has the document"""
        await load_document(self._repository, user_id, document_id)

    async def create(self, user_id: UUID, create: DocumentCreate) -> DocumentRead:
        """Store a new document and keep its first draft as version 1; Conflict when
        the user keeps the most of its kind already"""
        await self._make_room(user_id, create.body.kind)
        document = await self._repository.create(
            Document(
                user_id=user_id,
                kind=create.body.kind,
                title=create.title,
                body=_prepare_for_storage(create.body, await self._photo(user_id)),
            )
        )
        await self._keep(document, "Created")
        return await self._read(document)

    async def import_draft(
        self, user_id: UUID, title: str, body: AnyDocument, photo: bytes | None
    ) -> Document:
        """Store an import's draft as version 1, its photo becoming the user's when they
        have none; Conflict when the user keeps the most of its kind already"""
        await self._make_room(user_id, body.kind)
        if photo and await self._photo(user_id) is None:
            file = sha256(photo).hexdigest()
            await self._storage.put_private(f"{user_id}/{file}", photo, MediaType.PNG)
            await self._use_photo(
                user_id,
                PhotoUpload(
                    sha256=file,
                    media_type=MediaType.PNG,
                    size=len(photo),
                    filename=f"{title}.png",
                ),
            )
        document = await self._repository.create(
            Document(
                user_id=user_id,
                kind=body.kind,
                title=title,
                body=_prepare_for_storage(body, await self._photo(user_id)),
            )
        )
        await self._keep(document, "Imported")
        return document

    async def update(
        self, user_id: UUID, document_id: UUID, patch: DocumentUpdate
    ) -> DocumentRead:
        """Rename a document"""
        document = await load_document(self._repository, user_id, document_id)
        if patch.title is not None:
            document.title = patch.title
        return await self._read(document)

    async def edit(
        self, user_id: UUID, document_id: UUID, edits: DocumentEdits
    ) -> DocumentRead:
        """Make the user's own edits to the current draft"""
        document = await load_document(self._repository, user_id, document_id)
        try:
            document.body = apply_edits(document.body, edits.edits)
        except ValueError as error:
            raise InvalidInput(str(error)) from error
        return await self._read(document)

    async def set_master(self, user_id: UUID, document_id: UUID) -> DocumentRead:
        """Make a document the master of its kind, in place of any other"""
        document = await load_document(self._repository, user_id, document_id)
        await self._repository.update_unset_master(user_id, document.kind)
        document.master = True
        return await self._read(document)

    async def delete(self, user_id: UUID, document_id: UUID) -> None:
        """Remove a document with its versions and changesets; Conflict for a master"""
        document = await load_document(self._repository, user_id, document_id)
        if document.master:
            raise Conflict(
                f"Set another {document.kind.value.replace('_', ' ')} as master"
                " before deleting this one"
            )
        await self._repository.delete(document)

    async def templates(self, kind: DocumentKind) -> list[TemplateSpec]:
        """The templates a document of this kind can be printed with"""
        return await self._artifact.templates(kind)

    async def render(self, user_id: UUID, document_id: UUID) -> Render:
        """The current draft printed as a PDF, with how its pages came out"""
        return await self._artifact.render(
            signed(
                (await load_document(self._repository, user_id, document_id)).body,
                user_id,
                self._storage,
            )
        )

    def sign_photo_upload(self, user_id: UUID, upload: PhotoUpload) -> UploadTarget:
        """Where the browser uploads a photo, straight to storage"""
        return self._storage.upload_target(
            f"{user_id}/{upload.sha256}",
            upload.media_type,
            upload.size,
            b64encode(bytes.fromhex(upload.sha256)).decode(),
        )

    async def set_photo(
        self, user_id: UUID, document_id: UUID, upload: PhotoUpload
    ) -> DocumentRead:
        """Make an uploaded photo the user's photo in every document, adding it to
        this one when it shows none; Conflict until storage holds the file"""
        document = await load_document(self._repository, user_id, document_id)
        if await self._storage.size(f"{user_id}/{upload.sha256}") != upload.size:
            raise Conflict("The photo has not been uploaded")
        if not any(block.kind == "photo" for block in document.body.content.blocks):
            data = document.body.model_dump(mode="json")
            ids = {block["id"] for block in data["content"]["blocks"]}
            data["content"]["blocks"].insert(
                0,
                {
                    "kind": "photo",
                    "id": "photo" if "photo" not in ids else uuid4().hex,
                    "file": upload.sha256,
                },
            )
            data["assets"][upload.sha256] = {"media_type": upload.media_type}
            document.body = type(document.body).model_validate(data)
        await self._use_photo(user_id, upload)
        return await self._read(document)

    async def versions(self, user_id: UUID, document_id: UUID) -> list[VersionRead]:
        """Every kept version of a document, the latest first"""
        document = await load_document(self._repository, user_id, document_id)
        return [
            VersionRead.model_validate(version, from_attributes=True)
            for version in await self._repository.list_versions(document.id)
        ]

    async def keep_version(
        self, user_id: UUID, document_id: UUID, create: VersionCreate
    ) -> VersionRead:
        """Keep the current draft as the next version"""
        document = await load_document(self._repository, user_id, document_id)
        version = await self._keep(document, create.label)
        return VersionRead.model_validate(version, from_attributes=True)

    async def restore(
        self, user_id: UUID, document_id: UUID, version_id: UUID
    ) -> DocumentRead:
        """Keep the current draft as a version, then put a kept version back as the
        draft"""
        document = await load_document(self._repository, user_id, document_id)
        version = await self._repository.get_version(document.id, version_id)
        if version is None:
            raise NotFound("No such version")
        await self._keep(document, f"Before restoring version {version.number}")
        document.body = _prepare_for_storage(version.body, await self._photo(user_id))
        return await self._read(document)

    async def changesets(self, user_id: UUID, document_id: UUID) -> list[ChangesetRead]:
        """Every changeset proposed for a document, the latest first"""
        document = await load_document(self._repository, user_id, document_id)
        return [
            ChangesetRead.model_validate(row, from_attributes=True)
            for row in await self._repository.list_changesets([document.id])
        ]

    async def propose(
        self, user_id: UUID, document_id: UUID, changeset: Changeset
    ) -> ChangesetRead:
        """Store an agent's changeset for the user to accept or reject, adding its edits
        to the one still pending; the edits must apply to the current draft"""
        row = await propose(
            self._repository,
            await load_document(self._repository, user_id, document_id),
            changeset,
        )
        return ChangesetRead.model_validate(row, from_attributes=True)

    async def undo_edit(
        self, user_id: UUID, document_id: UUID, changeset_id: UUID, index: int
    ) -> ChangesetRead:
        """Take one edit out of a pending changeset, closing it as rejected when none
        is left; Conflict when the edits left no longer fit the draft"""
        document = await load_document(self._repository, user_id, document_id)
        row = await self._repository.get_changeset(document.id, changeset_id)
        if row is None or not 0 <= index < len(row.edits):
            raise NotFound("No such edit")
        if row.status is not ChangesetStatus.PENDING:
            raise Conflict("This changeset is already answered")
        edits = [e for i, e in enumerate(row.edits) if i != index]
        if not edits:
            row.status = ChangesetStatus.REJECTED
            row.decided_at = utcnow()
        else:
            try:
                apply_edits(document.body, edits)
            except ValueError as error:
                raise Conflict(
                    f"The other edits need this one to fit the document: {error}"
                ) from error
            row.edits = edits
        return ChangesetRead.model_validate(row, from_attributes=True)

    async def decide(
        self,
        user_id: UUID,
        document_id: UUID,
        changeset_id: UUID,
        decision: ChangesetDecision,
    ) -> ChangesetRead:
        """Accept a changeset, applying every edit to the draft and keeping a version,
        or reject it; Conflict once it is answered or when its edits no longer fit"""
        document = await load_document(self._repository, user_id, document_id)
        row = await self._repository.get_changeset(document.id, changeset_id)
        if row is None:
            raise NotFound("No such changeset")
        if row.status is decision.status:
            return ChangesetRead.model_validate(row, from_attributes=True)
        if row.status is not ChangesetStatus.PENDING:
            raise Conflict("This changeset is already answered")
        if decision.status is ChangesetStatus.ACCEPTED:
            try:
                edited = apply_edits(document.body, row.edits)
            except ValueError as error:
                raise Conflict(
                    f"These edits no longer fit the document: {error}"
                ) from error
            await self._keep(document, f"Before {row.agent}'s edits")
            document.body = edited
        row.status = decision.status
        row.decided_at = utcnow()
        return ChangesetRead.model_validate(row, from_attributes=True)

    async def copy_for_job(
        self, user_id: UUID, job_id: UUID, kind: DocumentKind, title: str
    ) -> Document | None:
        """The job's copy of the master of this kind, made the first time; None
        without a master, Conflict when the user keeps the most of this kind"""
        documents = await self._repository.list_documents(user_id)
        document = next(
            (d for d in documents if d.job_id == job_id and d.kind is kind), None
        )
        if document is not None:
            return document
        master = next((d for d in documents if d.master and d.kind is kind), None)
        if master is None:
            return None
        await self._make_room(user_id, kind)
        try:
            document = await self._repository.create(
                Document(
                    user_id=user_id,
                    kind=kind,
                    title=title,
                    body=master.body,
                    job_id=job_id,
                    copied_from=master.copied_from if master.job_id else master.id,
                )
            )
        except IntegrityError as error:
            raise Conflict("This job's documents are already being tailored") from error
        await self._keep(document, f"Copied from {master.title}")
        return document

    async def _start_over(
        self, user_id: UUID, copy: Document, master: Document, version_id: UUID
    ) -> bool:
        """Reset a job's copy to master once per version_id, rejecting its pending
        changeset and keeping its draft as that version; whether one was pending"""
        if await self._repository.get_version(copy.id, version_id):
            return False
        pending = _waiting(await self._repository.list_changesets([copy.id]))
        if pending:
            await self.decide(
                user_id,
                copy.id,
                pending.id,
                ChangesetDecision(status=ChangesetStatus.REJECTED),
            )
        await self._keep(
            copy, f"Before starting over from {master.title}"[:200], version_id
        )
        copy.body = master.body
        copy.copied_from = master.copied_from if master.job_id else master.id
        return pending is not None

    async def copy_to_job(
        self,
        user_id: UUID,
        document_id: UUID,
        job_id: UUID,
        name: str,
        copy_id: UUID,
        start_over: bool,
    ) -> tuple[Document, bool]:
        """The job's copy of the document's kind, made as copy_id or reset once per
        copy_id when start_over, and whether that rejected a pending changeset"""
        source = await load_document(self._repository, user_id, document_id)
        root = source.copied_from if source.job_id else source.id
        if (
            (copy := await self._repository.get_owned(Document, user_id, copy_id))
            and copy.copied_from == root
            and copy.job_id == job_id
        ):
            return copy, False
        if source.job_id == job_id:
            if not start_over or await self._repository.get_version(source.id, copy_id):
                return source, False
            if source.copied_from is None:
                raise Conflict(
                    "The document this copy was made from is deleted, so there is"
                    " nothing to start over from"
                )
            return source, await self._start_over(
                user_id,
                source,
                await load_document(self._repository, user_id, source.copied_from),
                copy_id,
            )
        copy = next(
            (
                d
                for d in await self._repository.list_documents(user_id)
                if d.job_id == job_id and d.kind is source.kind
            ),
            None,
        )
        if copy is not None:
            if start_over:
                return copy, await self._start_over(user_id, copy, source, copy_id)
            return copy, False
        await self._make_room(user_id, source.kind)
        try:
            copy = await self._repository.create(
                Document(
                    id=copy_id,
                    user_id=user_id,
                    kind=source.kind,
                    title=f"{source.title} for {name}"[:200],
                    body=source.body,
                    job_id=job_id,
                    copied_from=root,
                )
            )
        except IntegrityError as error:
            raise Conflict(
                "This job already has a tailored"
                f" {source.kind.value.replace('_', ' ')}. Edit that one instead."
            ) from error
        await self._keep(copy, f"Copied from {source.title}")
        return copy, False

    async def _read(self, document: Document) -> DocumentRead:
        """The document as the API returns it, flushed so updated_at is current"""
        await self._repository.flush()
        changesets = await self._repository.list_changesets([document.id])
        pending = _waiting(changesets)
        pending_body = (
            _applied(document.body, pending.changeset.edits) if pending else None
        )
        return DocumentRead(
            **_summary(document, _pending(changesets)).model_dump(),
            body=signed(document.body, document.user_id, self._storage),
            lines=[
                LineRead(id=line.id, text=line.text)
                for line in await self._repository.list_lines(document)
            ],
            pending_body=signed(pending_body, document.user_id, self._storage)
            if pending_body
            else None,
        )

    async def _keep(
        self, document: Document, label: str, version_id: UUID | None = None
    ) -> DocumentVersion:
        """Copy the current draft into the next version, under version_id if given"""
        return await self._repository.create(
            DocumentVersion(
                id=version_id,
                user_id=document.user_id,
                document_id=document.id,
                number=await self._repository.get_last_version_number(document.id) + 1,
                label=label,
                body=document.body,
            )
        )


__all__ = [
    "DocumentService",
    "load_document",
    "propose",
    "signed",
]
