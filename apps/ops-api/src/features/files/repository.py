from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select

from src.db.repository import Repository
from src.features.files.models import Asset


class FileRepository(Repository):
    async def list_assets(self, user_id: UUID) -> Sequence[Asset]:
        """The user's files not deleted, latest first"""
        return (
            await self._session.scalars(
                select(Asset)
                .where(Asset.user_id == user_id, Asset.deleted_at.is_(None))
                .order_by(Asset.created_at.desc())
            )
        ).all()

    async def get_asset(self, user_id: UUID, sha256: str) -> Asset | None:
        """The user's file with this SHA-256, deleted or not, if uploaded"""
        return await self._session.scalar(
            select(Asset).where(Asset.user_id == user_id, Asset.sha256 == sha256)
        )


__all__ = ["FileRepository"]
