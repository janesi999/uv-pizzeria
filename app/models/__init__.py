"""Všetky modely importuj sem, aby ich videl Alembic (Base.metadata)."""
from app.models.menu import DeliveryZone, Extra, Pizza, Surcharge
from app.models.outbox import OutboxOrder
from app.models.order import Customer, Order, OrderEvent, OrderItem, OrderItemMod
from app.models.setting import Setting
from app.models.user import User

__all__ = ["Customer", "DeliveryZone", "Extra", "Order", "OrderEvent", "OrderItem",
           "OrderItemMod", "OutboxOrder", "Pizza", "Setting", "Surcharge", "User"]
