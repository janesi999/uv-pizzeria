from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.timeutil import now_utc

ROLES = {"admin": "Admin", "pult": "Pult", "pekar": "Pekár", "rozvozar": "Rozvozár"}
# farby rozvozárov na výber (dobre rozlíšiteľné aj na slnku a v tlači)
COURIER_COLORS = ["#d62828", "#1d4ed8", "#15803d", "#c2410c", "#7e22ce", "#0e7490", "#be185d", "#4d7c0f"]


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    role: Mapped[str] = mapped_column(String(20))
    pin_hash: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    color: Mapped[str | None] = mapped_column(String(7), nullable=True)  # rozvozár: farba tlačidla na pulte
    # zvýši sa pri zmene PIN-u / deaktivácii → staré prihlásenia na zariadeniach prestanú platiť
    session_gen: Mapped[int] = mapped_column(Integer, default=1)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
