from app.domain.models import (
    EnrichedPromo,
    FridgeBadge,
    FridgeItem,
    MacroNutrients,
    Promo,
    ScanItem,
)

CATEGORY_META: dict[str, dict[str, str]] = {
    "protein": {"label": "Белок", "emoji": "🥩", "full_label": "🥩 Белок (мясо/рыба/яйца)"},
    "dairy": {"label": "Молочка", "emoji": "🥛", "full_label": "🥛 Молочка"},
    "carbs": {"label": "Крупы и хлеб", "emoji": "🌾", "full_label": "🌾 Крупы и хлеб"},
    "veggies_fruits": {"label": "Овощи и фрукты", "emoji": "🥦", "full_label": "🥦 Овощи и фрукты"},
    "fats_sauces": {"label": "Масла и соусы", "emoji": "🥑", "full_label": "🥑 Масла и соусы"},
    "snacks": {"label": "Снеки и сладкое", "emoji": "🍪", "full_label": "🍪 Снеки и сладкое"},
    "other": {"label": "Прочее", "emoji": "📦", "full_label": "📦 Прочее"},
}

# БЕЗ общего "филе", чтобы филе карпа/лосося не помечалось как курица
FRIDGE_KEYWORDS_MAP: dict[str, str] = {
    "куриц": "кури",
    "курин": "кури",
    "kurcz": "кури",
    "индей": "индей",
    "indyk": "индей",
    "говяд": "говяд",
    "wołow": "говяд",
    "свин": "свин",
    "wieprz": "свин",
    "лосос": "лосос",
    "łosoś": "лосос",
    "карп": "карп",
    "karp": "карп",
    "тунец": "тунец",
    "tuńczyk": "тунец",
    "яйц": "яйц",
    "jajk": "яйц",
    "творог": "творог",
    "twaróg": "творог",
    "сыр": "сыр",
    "йогурт": "йогурт",
    "jogurt": "йогурт",
    "скир": "скир",
    "skyr": "скир",
    "молок": "молок",
    "mleko": "молок",
}

_UNIT_ALIASES = {
    "g": ("g", 1.0),
    "г": ("g", 1.0),
    "gr": ("g", 1.0),
    "gram": ("g", 1.0),
    "kg": ("g", 1000.0),
    "кг": ("g", 1000.0),
    "ml": ("ml", 1.0),
    "мл": ("ml", 1.0),
    "l": ("ml", 1000.0),
    "л": ("ml", 1000.0),
    "pcs": ("pcs", 1.0),
    "pc": ("pcs", 1.0),
    "шт": ("pcs", 1.0),
    "шт.": ("pcs", 1.0),
}


def normalize_name(name: str) -> str:
    cleaned = name.strip()
    return cleaned.capitalize() if cleaned else cleaned


def normalize_unit_and_qty(quantity: float, unit: str) -> tuple[float, str]:
    raw = (unit or "g").strip().lower()
    canonical, factor = _UNIT_ALIASES.get(raw, (raw, 1.0))
    return round(float(quantity) * factor, 2), canonical


def calc_macros(item: ScanItem | FridgeItem) -> MacroNutrients:
    qty, unit = normalize_unit_and_qty(item.quantity, item.unit)
    multiplier = qty if unit == "pcs" else qty / 100.0
    return MacroNutrients(
        kcal=item.kcal_100g * multiplier,
        protein=item.protein_100g * multiplier,
        fat=item.fat_100g * multiplier,
        carbs=item.carbs_100g * multiplier,
    ).rounded()


def sum_macros(items: list[ScanItem]) -> MacroNutrients:
    total = MacroNutrients()
    for item in items:
        if item.is_food:
            total = total + calc_macros(item)
    return total.rounded()


def is_low_stock(item: FridgeItem) -> bool:
    qty, unit = normalize_unit_and_qty(item.quantity, item.unit)
    return (unit == "pcs" and qty <= 4) or (unit in ("g", "ml") and qty <= 250)


def index_fridge_by_name(items: list[FridgeItem]) -> dict[str, FridgeItem]:
    return {item.canonical_name.strip().lower(): item for item in items}


def enrich_promos_with_fridge(
    promos: list[Promo], fridge_items: list[FridgeItem]
) -> list[EnrichedPromo]:
    fridge_names = [i.canonical_name.strip().lower() for i in fridge_items]
    low_stock_names = [
        i.canonical_name.strip().lower() for i in fridge_items if is_low_stock(i)
    ]

    enriched: list[EnrichedPromo] = []
    for p in promos:
        discount_pct: int | None = None
        if (
            p.promo_price is not None
            and p.regular_price is not None
            and p.regular_price > p.promo_price
        ):
            discount_pct = round((1 - p.promo_price / p.regular_price) * 100)

        badge: FridgeBadge = None
        name_low = p.product_name.lower()
        for kw, target in FRIDGE_KEYWORDS_MAP.items():
            if kw in name_low:
                if any(target in low for low in low_stock_names):
                    badge = "low"
                elif not any(target in f for f in fridge_names) and p.protein_100g >= 10:
                    badge = "missing"
                break

        enriched.append(
            EnrichedPromo(promo=p, discount_pct=discount_pct, fridge_badge=badge)
        )
    return enriched