"""Vstupné dáta objednávky (z pultu, neskôr aj z webu)."""
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class RemovalIn(BaseModel):
    """Odobratá surovina zo zloženia, voliteľne nahradená štandardnou prílohou (bez príplatku)."""
    ingredient: str = Field(..., min_length=1, max_length=100)
    replacement_id: int | None = None

    @field_validator("ingredient")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class ItemIn(BaseModel):
    pizza_id: int
    half_pizza_id: int | None = None
    qty: int = Field(1, ge=1, le=50)
    extra_ids: list[int] = Field(default_factory=list, max_length=30)
    surcharge_codes: list[str] = Field(default_factory=list, max_length=10)
    folded: bool = False
    note: str = Field("", max_length=300)
    removals: list[RemovalIn] = Field(default_factory=list, max_length=30)


class OrderIn(BaseModel):
    type: Literal["rozvoz", "osobny_odber", "na_mieste"]
    source: Literal["telefon", "pizzeria", "web"] = "telefon"
    phone: str = Field("", max_length=30)
    name: str = Field("", max_length=100)
    address: str = Field("", max_length=255)
    zone_id: int | None = None
    table_number: str = Field("", max_length=20)
    payment: Literal["hotovost", "karta", "stravenky"] = "hotovost"
    note: str = Field("", max_length=500)
    requested_time: str | None = None  # "HH:MM" dnes; None = čo najskôr
    items: list[ItemIn] = Field(default_factory=list, max_length=100)

    @field_validator("phone", "name", "address", "table_number", "note")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("requested_time")
    @classmethod
    def _time(cls, v: str | None) -> str | None:
        if v in (None, ""):
            return None
        if not TIME_RE.match(v):
            raise ValueError("Čas musí byť v tvare HH:MM")
        return v


class WebOrderIn(OrderIn):
    """Objednávka z verejného webu (cloud). Zdroj je vždy „web“, súhlas so spracovaním údajov je povinný."""
    source: Literal["web"] = "web"
    type: Literal["rozvoz", "osobny_odber"]
    consent: bool = False
