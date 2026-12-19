from dataclasses import asdict, dataclass, field
from typing import Any, Literal

ImageType = Literal["fridge", "receipt", "meal"]
FridgeBadge = Literal["low", "missing"] | None


@dataclass(frozen=True)
class MacroNutrients:
    kcal: float = 0.0
    protein: float = 0.0
    fat: float = 0.0
    carbs: float = 0.0

    def rounded(self) -> "MacroNutrients":
        return MacroNutrients(
            kcal=round(self.kcal, 1),
            protein=round(self.protein, 1),
            fat=round(self.fat, 1),
            carbs=round(self.carbs, 1),
        )

    def __add__(self, other: "MacroNutrients") -> "MacroNutrients":
        return MacroNutrients(
            kcal=self.kcal + other.kcal,
            protein=self.protein + other.protein,
            fat=self.fat + other.fat,
            carbs=self.carbs + other.carbs,
        )

    def to_dict(self) -> dict[str, float]:
        return asdict(self.rounded())


@dataclass(frozen=True)
class FridgeItem:
    id: int
    canonical_name: str
    category: str
    quantity: float
    unit: str
    kcal_100g: float = 0.0
    protein_100g: float = 0.0
    fat_100g: float = 0.0
    carbs_100g: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ScanItem:
    canonical_name: str
    category: str
    quantity: float
    unit: str
    kcal_100g: float = 0.0
    protein_100g: float = 0.0
    fat_100g: float = 0.0
    carbs_100g: float = 0.0
    is_food: bool = True
    price: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScanItem":
        return cls(
            canonical_name=str(data.get("canonical_name", "")).strip(),
            category=str(data.get("category", "other")),
            quantity=float(data.get("quantity", 0)),
            unit=str(data.get("unit", "g")),
            kcal_100g=float(data.get("kcal_100g", 0) or 0),
            protein_100g=float(data.get("protein_100g", 0) or 0),
            fat_100g=float(data.get("fat_100g", 0) or 0),
            carbs_100g=float(data.get("carbs_100g", 0) or 0),
            is_food=bool(data.get("is_food", True)),
            price=float(data["price"]) if data.get("price") is not None else None,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ScanResult:
    image_type: ImageType
    items: list[ScanItem]
    meal_name: str | None = None
    store_name: str | None = None
    total_amount: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScanResult":
        return cls(
            image_type=data["image_type"],
            items=[ScanItem.from_dict(i) for i in data.get("items", [])],
            meal_name=data.get("meal_name"),
            store_name=data.get("store_name"),
            total_amount=(
                float(data["total_amount"])
                if data.get("total_amount") is not None
                else None
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "image_type": self.image_type,
            "meal_name": self.meal_name,
            "store_name": self.store_name,
            "total_amount": self.total_amount,
            "items": [i.to_dict() for i in self.items],
        }


@dataclass(frozen=True)
class ScanPreviewItem:
    item: ScanItem
    in_fridge: bool
    existing_qty: float
    projected_qty: float
    macros: MacroNutrients
    unit_mismatch: bool = False

    def to_api_dict(self) -> dict[str, Any]:
        d = self.item.to_dict()
        d.update(
            {
                "in_fridge": self.in_fridge,
                "existing_qty": self.existing_qty,
                "projected_qty": self.projected_qty,
                "macros": self.macros.to_dict(),
                "unit_mismatch": self.unit_mismatch,
            }
        )
        return d


@dataclass(frozen=True)
class ScanPreview:
    image_type: ImageType
    items: list[ScanPreviewItem]
    total_macros: MacroNutrients
    meal_name: str | None = None
    store_name: str | None = None
    total_amount: float | None = None

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "image_type": self.image_type,
            "meal_name": self.meal_name,
            "store_name": self.store_name,
            "total_amount": self.total_amount,
            "items": [i.to_api_dict() for i in self.items],
            "total_macros": self.total_macros.to_dict(),
        }


@dataclass(frozen=True)
class DailyProgress:
    kcal: float
    protein: float
    fat: float
    carbs: float
    protein_goal: float
    kcal_goal: float

    def to_dict(self) -> dict[str, float]:
        return asdict(self)


@dataclass(frozen=True)
class ConfirmOutcome:
    status: Literal["meal_logged", "receipt_saved", "fridge_updated"]
    added_count: int = 0
    macros: MacroNutrients | None = None
    progress: DailyProgress | None = None

    def to_api_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"status": self.status}
        if self.status == "meal_logged":
            data["macros"] = self.macros.to_dict() if self.macros else None
            data["progress"] = self.progress.to_dict() if self.progress else None
        else:
            data["added_count"] = self.added_count
        return data


@dataclass(frozen=True)
class MealRecord:
    id: int
    meal_name: str
    kcal: float
    protein: float
    fat: float
    carbs: float
    time_str: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExpenseStat:
    category: str
    spent: float


@dataclass(frozen=True)
class Recipe:
    title: str
    cook_time_min: int
    instructions: str
    ingredients: list[ScanItem]
    totals: MacroNutrients = field(default_factory=MacroNutrients)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Recipe":
        return cls(
            title=str(data.get("title", "Рецепт")),
            cook_time_min=int(data.get("cook_time_min", 15) or 15),
            instructions=str(data.get("instructions", "")),
            ingredients=[ScanItem.from_dict(i) for i in data.get("ingredients", [])],
            totals=MacroNutrients(**data["totals"]) if data.get("totals") else MacroNutrients(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "cook_time_min": self.cook_time_min,
            "instructions": self.instructions,
            "ingredients": [i.to_dict() for i in self.ingredients],
            "totals": self.totals.to_dict(),
        }


@dataclass(frozen=True)
class StoreInfo:
    key: str
    name: str
    emoji: str
    provider_type: str = "blix"
    blix_slug: str = ""

    def to_public_dict(self) -> dict[str, str]:
        return {"key": self.key, "name": self.name, "emoji": self.emoji}


@dataclass(frozen=True)
class Promo:
    product_name: str
    promo_type: str = ""
    promo_price: float | None = None
    regular_price: float | None = None
    price_unit: str = ""
    promo_condition: str = ""
    valid_until: str = ""
    protein_100g: float = 0.0
    leaflet_id: str = ""
    fetched_at: str | None = None


@dataclass(frozen=True)
class EnrichedPromo:
    promo: Promo
    discount_pct: int | None
    fridge_badge: FridgeBadge

    def to_api_dict(self) -> dict[str, Any]:
        d = asdict(self.promo)
        d["discount_pct"] = self.discount_pct
        d["fridge_badge"] = self.fridge_badge
        return d


@dataclass(frozen=True)
class PromoFetchResult:
    promos: list[Promo]
    unchanged: bool = False


@dataclass(frozen=True)
class PromosResponse:
    stores: list[StoreInfo]
    active_store: str
    store_name: str
    leaflet_id: str | None
    from_cache: bool
    promos: list[EnrichedPromo]

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "stores": [s.to_public_dict() for s in self.stores],
            "active_store": self.active_store,
            "store_name": self.store_name,
            "leaflet_id": self.leaflet_id,
            "from_cache": self.from_cache,
            "promos": [p.to_api_dict() for p in self.promos],
        }