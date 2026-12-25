from datetime import datetime

from sqlalchemy import DateTime, Index, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """The harness's own tables, which its Alembic migrations create"""


class TaskOwner(Base):
    """Which process runs a running A2A task, and when it last said it is alive"""

    __tablename__ = "task_owners"
    __table_args__ = (Index("ix_task_owners_heartbeat", "heartbeat_at"),)

    task_id: Mapped[str] = mapped_column(Text, primary_key=True)
    owner: Mapped[str] = mapped_column(Text)
    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


__all__ = ["Base", "TaskOwner"]
