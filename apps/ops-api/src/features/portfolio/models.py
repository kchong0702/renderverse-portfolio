from __future__ import annotations

from datetime import datetime

from pydantic import TypeAdapter
from sqlalchemy import DateTime, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, PydanticJson, utcnow
from src.db.mixins import AuditMixin, IdMixin, UserScopedMixin
from src.features.portfolio.schemas import Snapshot


class PortfolioRelease(IdMixin, UserScopedMixin, AuditMixin, Base):
    __tablename__ = "portfolio_releases"
    __table_args__ = (
        UniqueConstraint("user_id", "number"),
        Index(
            "uq_portfolio_releases_live",
            "user_id",
            unique=True,
            postgresql_where=text("live"),
            sqlite_where=text("live"),
        ),
    )

    number: Mapped[int]
    """Counts up from 1 for each user"""

    snapshot: Mapped[Snapshot] = mapped_column(PydanticJson(TypeAdapter(Snapshot)))
    """What the site shows; never changed once published"""

    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    """When the release was published"""

    live: Mapped[bool] = mapped_column(default=False)
    """The release the site serves; one per user once any is published"""


__all__ = ["PortfolioRelease"]
