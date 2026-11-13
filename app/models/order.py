import uuid
from datetime import datetime, timedelta

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User
from app.timeutil import now_utc

# ---- číselníky ----

ORDER_TYPES = {"rozvoz": "Rozvoz", "osobny_odber": "Osobný odber", "na_mieste": "Na mieste"}
SOURCES = {"telefon": "Telefón", "pizzeria": "Pizzeria", "web": "Web"}
PAYMENTS = {"hotovost": "Hotovosť", "karta": "Karta", "stravenky": "Stravenky"}
STATUSES = {
    "caka_na_schvalenie": "Čaká na schválenie",
    "prijata": "Prijatá",
    "pecie_sa": "Pečie sa",
    "upecena": "Upečená",
    "na_ceste": "Na ceste",
    "dorucena": "Doručená",
    "vydana": "Vydaná",
    "zamietnuta": "Zamietnutá",
    "zrusena": "Zrušená",
}
ACTIVE_STATUSES = ("caka_na_schvalenie", "prijata", "pecie_sa", "upecena", "na_ceste")
FINAL_STATUSES = ("dorucena", "vydana", "zamietnuta", "zrusena")


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    phone: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(100), default="")
    last_address: Mapped[str] = mapped_column(String(255), default="")
    last_zone_id: Mapped[int | None] = mapped_column(
        ForeignKey("delivery_zones.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    orders: Mapped[list["Order"]] = relationship(back_populates="customer")


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    daily_number: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(20))
    type: Mapped[str] = mapped_column(String(20))
    table_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    status: Mapped[str] = mapped_column(String(30), index=True)
    customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL"), nullable=True)
    name: Mapped[str] = mapped_column(String(100), default="")
    phone: Mapped[str] = mapped_column(String(30), default="")
    address: Mapped[str] = mapped_column(String(255), default="")
    zone_id: Mapped[int | None] = mapped_column(
        ForeignKey("delivery_zones.id", ondelete="SET NULL"), nullable=True)
    zone_name: Mapped[str] = mapped_column(String(100), default="")
    payment: Mapped[str] = mapped_column(String(20))
    note: Mapped[str] = mapped_column(Text, default="")
    requested_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    estimated_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    proposed_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # čas rozvozu zóny v čase objednania – kuchyňa musí mať hotovo o toľko skôr
    delivery_minutes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    subtotal_cents: Mapped[int] = mapped_column(Integer, default=0)
    delivery_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    # rozvozár – dá sa priradiť aj dodatočne (po doručení) a kedykoľvek zmeniť
    courier_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    created_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    customer: Mapped[Customer | None] = relationship(back_populates="orders")
    courier: Mapped["User | None"] = relationship(lazy="joined")
    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan", order_by="OrderItem.id")
    events: Mapped[list["OrderEvent"]] = relationship(
        back_populates="order", cascade="all, delete-orphan", order_by="OrderEvent.id")

    @property
    def pizza_count(self) -> int:
        return sum(i.qty for i in self.items)

    @property
    def target_time(self) -> datetime | None:
        """Kedy to zákazník dostane (UTC): zvolený čas, inak odhad."""
        return self.requested_time or self.estimated_time

    @property
    def ready_by(self) -> datetime:
        """Dokedy musí kuchyňa dopiecť (UTC) – pri rozvoze o čas rozvozu skôr."""
        t = self.target_time
        if t is None:
            return self.created_at
        return t - timedelta(minutes=self.delivery_minutes or 0)

    @property
    def needs_courier(self) -> bool:
        """Rozvoz, ktorý už odchádza / odišiel, ale nemá zapísaného rozvozára – na pulte zvýraznený."""
        return self.type == "rozvoz" and self.courier_id is None and self.status in ("upecena", "na_ceste", "dorucena")

    @property
    def size_check(self) -> bool:
        """Veľká webová objednávka „čo najskôr“ čaká na potvrdenie pultom alebo kuchyňou."""
        return self.status == "caka_na_schvalenie" and self.source == "web" and self.requested_time is None

    @property
    def awaiting_customer(self) -> bool:
        """Kuchyňa navrhla iný čas a čaká sa na odpoveď zákazníka."""
        return self.status == "caka_na_schvalenie" and self.proposed_time is not None


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    pizza_id: Mapped[int | None] = mapped_column(ForeignKey("pizzas.id", ondelete="SET NULL"), nullable=True)
    pizza_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pizza_name: Mapped[str] = mapped_column(String(100))
    unit_price_cents: Mapped[int] = mapped_column(Integer)  # základná cena pizze (pri pol na pol drahšia)
    qty: Mapped[int] = mapped_column(Integer, default=1)
    note: Mapped[str] = mapped_column(Text, default="")
    folded: Mapped[bool] = mapped_column(Boolean, default=False)  # prekladaná
    half_pizza_id: Mapped[int | None] = mapped_column(ForeignKey("pizzas.id", ondelete="SET NULL"), nullable=True)
    half_pizza_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    half_pizza_name: Mapped[str | None] = mapped_column(String(100), nullable=True)

    order: Mapped[Order] = relationship(back_populates="items")
    mods: Mapped[list["OrderItemMod"]] = relationship(
        back_populates="item", cascade="all, delete-orphan", order_by="OrderItemMod.id")

    @property
    def unit_total_cents(self) -> int:
        return self.unit_price_cents + sum(m.price_cents for m in self.mods if not m.included)

    @property
    def line_total_cents(self) -> int:
        return self.unit_total_cents * self.qty

    @property
    def title(self) -> str:
        if self.half_pizza_name:
            return f"½ {self.pizza_name} + ½ {self.half_pizza_name}"
        return self.pizza_name


class OrderItemMod(Base):
    __tablename__ = "order_item_mods"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_item_id: Mapped[int] = mapped_column(ForeignKey("order_items.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # extra | surcharge
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    code: Mapped[str | None] = mapped_column(String(50), nullable=True)  # kód príplatku / kategória prílohy
    name: Mapped[str] = mapped_column(String(100))
    price_cents: Mapped[int] = mapped_column(Integer)
    included: Mapped[bool] = mapped_column(Boolean, default=False)
    # kind = „removal“: name = odobratá surovina, replacement_name = náhrada (alebo None = len „bez“)
    replacement_name: Mapped[str | None] = mapped_column(String(100), nullable=True)

    item: Mapped[OrderItem] = relationship(back_populates="mods")

    @property
    def is_removal(self) -> bool:
        return self.kind == "removal"

    @property
    def label(self) -> str:
        if self.is_removal:
            return f"{self.name} → {self.replacement_name}" if self.replacement_name else f"bez {self.name}"
        return self.name


class OrderEvent(Base):
    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    to_status: Mapped[str] = mapped_column(String(30))
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # users pribudnú v Etape 4
    user_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)  # napr. „navrhnutý čas 19:30“
    at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    order: Mapped[Order] = relationship(back_populates="events")
