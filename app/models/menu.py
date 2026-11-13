from sqlalchemy import Boolean, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

BASES = ("paradajkovy", "smotanovy")
EXTRA_CATEGORIES = ("standard", "premium", "dressing")


class Pizza(Base):
    __tablename__ = "pizzas"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(Integer, unique=True)
    name: Mapped[str] = mapped_column(String(100))
    ingredients: Mapped[str] = mapped_column(Text, default="")
    weight_g: Mapped[int | None] = mapped_column(Integer, nullable=True)
    allergens: Mapped[str] = mapped_column(String(50), default="")  # "1,7"
    price_cents: Mapped[int] = mapped_column(Integer)
    base: Mapped[str] = mapped_column(String(20), default="paradajkovy")
    included_extras: Mapped[int] = mapped_column(Integer, default=0)
    can_fold: Mapped[bool] = mapped_column(Boolean, default=False)
    available: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    image: Mapped[str | None] = mapped_column(String(255), nullable=True)

    @property
    def allergen_list(self) -> list[int]:
        return [int(a) for a in self.allergens.split(",") if a.strip()]


class Extra(Base):
    __tablename__ = "extras"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    amount: Mapped[str] = mapped_column(String(20), default="")
    price_cents: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(20), default="standard")
    available: Mapped[bool] = mapped_column(Boolean, default=True)


class Surcharge(Base):
    __tablename__ = "surcharges"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    price_cents: Mapped[int] = mapped_column(Integer)
    available: Mapped[bool] = mapped_column(Boolean, default=True)


class DeliveryZone(Base):
    __tablename__ = "delivery_zones"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    min_order_cents: Mapped[int] = mapped_column(Integer, default=0)
    delivery_minutes: Mapped[int] = mapped_column(Integer, default=30)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


ALLERGENS = {
    1: "Obilniny obsahujúce lepok", 2: "Kôrovce", 3: "Vajcia", 4: "Ryby", 5: "Arašidy",
    6: "Sója", 7: "Mlieko", 8: "Orechy", 9: "Zeler", 10: "Horčica", 11: "Sezam",
    12: "Oxid siričitý a siričitany", 13: "Vlčí bôb", 14: "Mäkkýše",
}
