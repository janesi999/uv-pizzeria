"""Ceny sú vždy celé čísla v centoch. Tu je prevod z/do textu v eurách."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def format_eur(cents: int | None) -> str:
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100},{cents % 100:02d} €"


def format_eur_input(cents: int | None) -> str:
    """Hodnota do formulárového políčka, napr. 800 -> '8,00'."""
    if cents is None:
        return ""
    return format_eur(cents).removesuffix(" €")


def parse_eur(text: str) -> int:
    """'8,50' / '8.50' / '8' / '8,50 €' -> 850. Pri chybe ValueError."""
    cleaned = text.replace("€", "").replace(" ", "").replace(" ", "").replace(",", ".")
    if not cleaned:
        raise ValueError("Cena je povinná")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise ValueError(f"Neplatná cena: {text!r}") from None
    if value < 0:
        raise ValueError("Cena nesmie byť záporná")
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
