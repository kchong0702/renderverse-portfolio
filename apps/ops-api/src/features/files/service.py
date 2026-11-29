from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.adapters.storage import LocalStorage, Storage
from src.core.exceptions import InvalidInput, NotFound
from src.features.files.enums import MediaType
from src.features.files.repository import FileRepository


class FileService:
    def __init__(self, session: AsyncSession, storage: Storage):
        """Read assets through a repository on the session and files from the local
        storage; NotFound on R2, which browsers reach directly"""
        if not isinstance(storage, LocalStorage):
            raise NotFound("Files are uploaded to and read from R2")
        self._repository = FileRepository(session)
        self._storage = storage

    async def receive_upload(
        self,
        user_id: UUID,
        sha256: str,
        media_type: MediaType,
        body: AsyncIterator[bytes],
    ) -> None:
        """Keep a file uploaded under the user's key, checked as R2 checks it"""
        digest, size = hashlib.sha256(), 0
        with self._storage.write_private(f"{user_id}/{sha256}") as file:
            async for chunk in body:
                size += len(chunk)
                if size > media_type.max_bytes:
                    raise InvalidInput(media_type.too_large)
                digest.update(chunk)
                file.write(chunk)
            if digest.hexdigest() != sha256:
                raise InvalidInput("The file does not match its SHA-256")

    async def signed_file(
        self, user_id: UUID, sha256: str, expires: int, signature: str
    ) -> tuple[Path, MediaType]:
        """Where a kept file is and its type, when the URL's signature holds"""
        key = f"{user_id}/{sha256}"
        asset = await self._repository.get_asset(user_id, sha256)
        path = self._storage.private_path(key)
        if (
            not self._storage.signed(key, expires, signature)
            or asset is None
            or path is None
        ):
            raise NotFound("No such file")
        return path, asset.media_type


__all__ = ["FileService"]
