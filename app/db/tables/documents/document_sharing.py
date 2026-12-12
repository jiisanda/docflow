from typing import List, Optional

from datetime import datetime, timezone
from sqlalchemy import (
    ARRAY,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped

from app.db.models import Base


class DocumentSharing(Base):
    __tablename__ = "share_url"
    # One active link per file per owner. Different users may share files with the same name.
    __table_args__ = (
        UniqueConstraint("owner_id", "filename", name="uq_share_url_owner_filename"),
    )

    url_id: str = Column(String, primary_key=True, nullable=False, unique=True)
    filename: str = Column(String, nullable=False)
    owner_id: Mapped[str] = Column(String, ForeignKey("users.id"), nullable=False)
    url: str = Column(String, unique=True)
    expires_at = Column(
        DateTime(timezone=True),
        default=datetime.now(timezone.utc),
    )
    visits: int = Column(Integer)
    share_to: Optional[List[str]] = Column(ARRAY(String))
