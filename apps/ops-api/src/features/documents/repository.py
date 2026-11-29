from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from document_schema import DocumentKind
from sqlalchemy import func, select, update

from src.db.repository import Repository
from src.features.documents.models import Document, DocumentChangeset, DocumentVersion
from src.features.imports import Import, SourceLine


class DocumentRepository(Repository):
    async def list_documents(self, user_id: UUID) -> Sequence[Document]:
        """The user's documents, masters first, then the latest changed"""
        return (
            await self._session.scalars(
                select(Document)
                .where(Document.user_id == user_id)
                .order_by(Document.master.desc(), Document.updated_at.desc())
            )
        ).all()

    async def update_unset_master(self, user_id: UUID, kind: DocumentKind) -> None:
        """Unmark the user's master document of this kind, if there is one"""
        await self._session.execute(
            update(Document)
            .where(Document.user_id == user_id, Document.kind == kind)
            .values(master=False)
            .execution_options(synchronize_session="fetch")
        )

    async def list_versions(self, document_id: UUID) -> Sequence[DocumentVersion]:
        """A document's versions, the latest first"""
        return (
            await self._session.scalars(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == document_id)
                .order_by(DocumentVersion.number.desc())
            )
        ).all()

    async def get_version(
        self, document_id: UUID, version_id: UUID
    ) -> DocumentVersion | None:
        """One of the document's versions, or None when it is another's"""
        version = await self._session.get(DocumentVersion, version_id)
        return version if version and version.document_id == document_id else None

    async def get_last_version_number(self, document_id: UUID) -> int:
        """The highest version number of a document; 0 before its first"""
        return (
            await self._session.scalar(
                select(func.max(DocumentVersion.number)).where(
                    DocumentVersion.document_id == document_id
                )
            )
        ) or 0

    async def list_changesets(
        self, document_ids: Sequence[UUID]
    ) -> Sequence[DocumentChangeset]:
        """The changesets for these documents, the latest first"""
        return (
            await self._session.scalars(
                select(DocumentChangeset)
                .where(DocumentChangeset.document_id.in_(document_ids))
                .order_by(DocumentChangeset.created_at.desc())
            )
        ).all()

    async def get_changeset(
        self, document_id: UUID, changeset_id: UUID
    ) -> DocumentChangeset | None:
        """One of the document's changesets, or None when it is another's"""
        changeset = await self._session.get(DocumentChangeset, changeset_id)
        return changeset if changeset and changeset.document_id == document_id else None

    async def list_lines(self, document: Document) -> list[SourceLine]:
        """The lines of the import that made the document or of the one it was copied
        from; none for one not imported or a job's copy whose source was deleted"""
        if document.copied_from is not None:
            document = await self._session.get_one(Document, document.copied_from)
        if document.job_id is not None:
            return []
        return (
            await self._session.scalar(
                select(Import.lines)
                .where(Import.document_id == document.id, Import.lines.is_not(None))
                .limit(1)
            )
            or []
        )

    async def flush(self) -> None:
        """Write pending changes so update timestamps are filled in"""
        await self._session.flush()


__all__ = ["DocumentRepository"]
