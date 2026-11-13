"""Všetky modely importuj sem, aby ich videl Alembic (Base.metadata)."""
from app.models.menu import DeliveryZone, Extra, Pizza, Surcharge
from app.models.setting import Setting

__all__ = ["DeliveryZone", "Extra", "Pizza", "Setting", "Surcharge"]
