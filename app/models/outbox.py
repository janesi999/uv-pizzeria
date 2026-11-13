"""Len v cloude: webové objednávky čakajúce na doručenie do pizzerie (SPEC 2, 6)."""
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.timeutil import now_utc


class OutboxOrder(Base):
    __tablename__ = "outbox"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)  # UUID objednávky – rovnaké aj v pizzerii
    token: Mapped[str] = mapped_column(String(64))  # zákazník ním vidí stav svojej objednávky
    payload: Mapped[str] = mapped_column(Text)      # JSON vo formáte OrderIn
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # stav pre zákazníka – posiela ho pizzeria; „odoslana“ = ešte nie je v pizzerii
    status: Mapped[str] = mapped_column(String(30), default="odoslana")
    daily_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    requested_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    estimated_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    proposed_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
