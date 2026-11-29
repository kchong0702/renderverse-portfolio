from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from document_schema import Changeset, DocumentKind, TemplateSpec
from fastapi import APIRouter, Depends, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.adapters.storage import UploadTarget
from src.clients.artifact import Render
from src.core.auth import CurrentUserDep
from src.core.config import get_settings
from src.db.session import SessionDep
from src.features.documents.schemas import (
    ChangesetDecision,
    ChangesetRead,
    DocumentCreate,
    DocumentEdits,
    DocumentRead,
    DocumentSummary,
    DocumentUpdate,
    PhotoUpload,
    VersionCreate,
    VersionRead,
)
from src.features.documents.service import DocumentService
from src.features.imports import ImportRead, ImportServiceDep, ImportSource

if TYPE_CHECKING:
    from src.app.container import Container


router = APIRouter(prefix="/documents", tags=["documents"])


def document_service(session: AsyncSession, container: "Container") -> DocumentService:
    """The documents service on the session, its clients from the container"""
    return DocumentService(
        session,
        container.artifact(),
        container.storage(),
        get_settings().documents,
    )


def get_document_service(session: SessionDep, request: Request) -> DocumentService:
    """The documents service on the request's database session"""
    return document_service(session, request.app.state.container)


DocumentServiceDep = Annotated[DocumentService, Depends(get_document_service)]


@router.get("")
async def list_documents(
    user: CurrentUserDep, service: DocumentServiceDep
) -> list[DocumentSummary]:
    """Every résumé, CV and cover letter, masters first"""
    return await service.documents(user.id)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_document(
    create: DocumentCreate, user: CurrentUserDep, service: DocumentServiceDep
) -> DocumentRead:
    """Add a document; its first draft is kept as version 1"""
    return await service.create(user.id, create)


@router.get("/templates")
async def list_templates(
    kind: DocumentKind, _: CurrentUserDep, service: DocumentServiceDep
) -> list[TemplateSpec]:
    """The templates a document of this kind can be printed with, from
    artifact-service"""
    return await service.templates(kind)


@router.get("/imports")
async def list_imports(
    user: CurrentUserDep, service: ImportServiceDep
) -> list[ImportRead]:
    """Every résumé uploaded in Documents, the latest first"""
    return await service.imports(user.id, ImportSource.DOCUMENTS)


@router.post("/imports", status_code=status.HTTP_201_CREATED)
async def start_import(
    file: UploadFile, user: CurrentUserDep, service: ImportServiceDep
) -> ImportRead:
    """Store a PDF or Word résumé and queue its import; an earlier import still
    queued or processing is abandoned"""
    return await service.upload(
        user.id,
        ImportSource.DOCUMENTS,
        file.filename or "resume",
        file.content_type or "",
        await file.read(),
    )


@router.delete("/imports/{import_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_import(
    import_id: UUID, user: CurrentUserDep, service: ImportServiceDep
) -> None:
    """Abandon an import still queued or processing"""
    await service.delete(user.id, import_id)


@router.post("/photo/uploads")
async def sign_photo_upload(
    upload: PhotoUpload, user: CurrentUserDep, service: DocumentServiceDep
) -> UploadTarget:
    """Where to PUT a résumé photo; 422 for a type or size documents don't take"""
    return service.sign_photo_upload(user.id, upload)


@router.get("/{document_id}")
async def read_document(
    document_id: UUID, user: CurrentUserDep, service: DocumentServiceDep
) -> DocumentRead:
    """One document with its current draft"""
    return await service.get(user.id, document_id)


@router.patch("/{document_id}")
async def update_document(
    document_id: UUID,
    patch: DocumentUpdate,
    user: CurrentUserDep,
    service: DocumentServiceDep,
) -> DocumentRead:
    """Rename a document"""
    return await service.update(user.id, document_id, patch)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: UUID, user: CurrentUserDep, service: DocumentServiceDep
) -> None:
    """Delete a document with its versions and changesets"""
    await service.delete(user.id, document_id)


@router.post("/{document_id}/edits")
async def edit_document(
    document_id: UUID,
    edits: DocumentEdits,
    user: CurrentUserDep,
    service: DocumentServiceDep,
) -> DocumentRead:
    """Make the user's own edits to the draft, such as new wording or a new design"""
    return await service.edit(user.id, document_id, edits)


@router.put("/{document_id}/master")
async def set_master(
    document_id: UUID, user: CurrentUserDep, service: DocumentServiceDep
) -> DocumentRead:
    """Make the document the master of its kind"""
    return await service.set_master(user.id, document_id)


@router.put("/{document_id}/photo")
async def set_photo(
    document_id: UUID,
    upload: PhotoUpload,
    user: CurrentUserDep,
    service: DocumentServiceDep,
) -> DocumentRead:
    """Make an uploaded photo the user's photo in every document, adding it to this
    one when it shows none; 409 until the photo is uploaded"""
    return await service.set_photo(user.id, document_id, upload)


@router.get("/{document_id}/render")
async def render_document(
    document_id: UUID, user: CurrentUserDep, service: DocumentServiceDep
) -> Render:
    """The draft printed as a PDF by artifact-service, with its page report"""
    return await service.render(user.id, document_id)


@router.get("/{document_id}/versions")
async def list_versions(
    document_id: UUID, user: CurrentUserDep, service: DocumentServiceDep
) -> list[VersionRead]:
    """Every kept version, the latest first"""
    return await service.versions(user.id, document_id)


@router.post("/{document_id}/versions", status_code=status.HTTP_201_CREATED)
async def keep_version(
    document_id: UUID,
    create: VersionCreate,
    user: CurrentUserDep,
    service: DocumentServiceDep,
) -> VersionRead:
    """Keep the current draft as the next version"""
    return await service.keep_version(user.id, document_id, create)


@router.post("/{document_id}/versions/{version_id}/restore")
async def restore_version(
    document_id: UUID,
    version_id: UUID,
    user: CurrentUserDep,
    service: DocumentServiceDep,
) -> DocumentRead:
    """Put a kept version back as the draft"""
    return await service.restore(user.id, document_id, version_id)


@router.get("/{document_id}/changesets")
async def list_changesets(
    document_id: UUID, user: CurrentUserDep, service: DocumentServiceDep
) -> list[ChangesetRead]:
    """Every changeset proposed for the document, the latest first"""
    return await service.changesets(user.id, document_id)


@router.post("/{document_id}/changesets", status_code=status.HTTP_201_CREATED)
async def propose_changeset(
    document_id: UUID,
    changeset: Changeset,
    user: CurrentUserDep,
    service: DocumentServiceDep,
) -> ChangesetRead:
    """Store an agent's changeset for the user to answer"""
    return await service.propose(user.id, document_id, changeset)


@router.delete("/{document_id}/changesets/{changeset_id}/edits/{index}")
async def undo_edit(
    document_id: UUID,
    changeset_id: UUID,
    index: int,
    user: CurrentUserDep,
    service: DocumentServiceDep,
) -> ChangesetRead:
    """Take one edit out of the pending changeset; the last one closes it"""
    return await service.undo_edit(user.id, document_id, changeset_id, index)


@router.put("/{document_id}/changesets/{changeset_id}")
async def decide_changeset(
    document_id: UUID,
    changeset_id: UUID,
    decision: ChangesetDecision,
    user: CurrentUserDep,
    service: DocumentServiceDep,
) -> ChangesetRead:
    """Accept every edit of the changeset into the draft, or reject it"""
    return await service.decide(user.id, document_id, changeset_id, decision)
