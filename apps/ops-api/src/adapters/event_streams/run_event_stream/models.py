from typing import Any

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base
from src.db.mixins import AuditMixin, UserScopedMixin


class AgentEvent(UserScopedMixin, AuditMixin, Base):
    __tablename__ = "agent_events"

    run_id: Mapped[str] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), primary_key=True
    )
    """The run the event belongs to"""

    seq: Mapped[int] = mapped_column(primary_key=True)
    """The event's number in its run, from 1"""

    data: Mapped[dict[str, Any]]
    """The event"""


__all__ = ["AgentEvent"]
