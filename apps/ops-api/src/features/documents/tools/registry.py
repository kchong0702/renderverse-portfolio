from functools import partial
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.adapters.storage import Storage
from src.core.config import DocumentsSettings
from src.core.runners import ReadTool, Tool, WriteTool
from src.features.documents.schemas import ProposeChangesetRequest, ReadDocumentRequest
from src.features.documents.tools.documents import DocumentsRequest, documents
from src.features.documents.tools.propose_changeset import propose_changeset
from src.features.documents.tools.read_document import read_document


def document_tools(
    factory: async_sessionmaker[AsyncSession],
    storage: Storage,
    limits: DocumentsSettings,
) -> list[Tool[Any]]:
    """The documents' tools"""
    return [
        ReadTool("documents", DocumentsRequest, partial(documents, factory, limits)),
        WriteTool("propose_changeset", ProposeChangesetRequest, propose_changeset),
        ReadTool(
            "read_document",
            ReadDocumentRequest,
            partial(read_document, factory, storage),
        ),
    ]


__all__ = ["document_tools"]
