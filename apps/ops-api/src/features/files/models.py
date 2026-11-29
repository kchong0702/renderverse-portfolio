from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, EnumString
from src.db.mixins import AuditMixin, IdMixin, UserScopedMixin
from src.features.files.enums import MediaType


class Asset(IdMixin, UserScopedMixin, AuditMixin, Base):
    __tablename__ = "assets"
    __table_args__ = (UniqueConstraint("user_id", "sha256"),)

    sha256: Mapped[str] = mapped_column(String(64))
    """Hex SHA-256 of the file, its key in storage under the user's id"""

    media_type: Mapped[MediaType] = mapped_column(EnumString(MediaType))
    """The file's type"""

    size: Mapped[int]
    """Bytes"""

    filename: Mapped[str] = mapped_column(String(255), default="")
    """The name the file was uploaded with"""

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    """When it stopped being the résumé photo; storage keeps its bytes for the
    versions that show it. None while it is in use"""


__all__ = ["Asset"]
