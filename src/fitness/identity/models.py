from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin


class User(IdMixin, TimestampMixin, Base):
    """A local account, keyed by whichever identity provider vouched for the subject."""

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("identity_provider", "subject"),)

    identity_provider: Mapped[str] = mapped_column()
    subject: Mapped[str] = mapped_column()
