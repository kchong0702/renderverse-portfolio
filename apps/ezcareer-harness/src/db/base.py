from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """The harness's own tables, which its Alembic migrations create"""


__all__ = ["Base"]
