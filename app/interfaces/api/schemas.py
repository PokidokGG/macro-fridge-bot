from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from app.domain.models import ScanItem, ScanResult


class ProductPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    canonical_name: str
    category: str = "other"
    quantity: float
    unit: str = "g"
    kcal_100g: float = 0.0
    protein_100g: float = 0.0
    fat_100g: float = 0.0
    carbs_100g: float = 0.0
    is_food: bool = True
    price: float | None = None

    def to_domain(self) -> ScanItem:
        return ScanItem(
            canonical_name=self.canonical_name,
            category=self.category,
            quantity=self.quantity,
            unit=self.unit,
            kcal_100g=self.kcal_100g,
            protein_100g=self.protein_100g,
            fat_100g=self.fat_100g,
            carbs_100g=self.carbs_100g,
            is_food=self.is_food,
            price=self.price,
        )


class FridgeQtyUpdate(BaseModel):
    quantity: float = Field(ge=0, le=100000)


class GoalUpdate(BaseModel):
    protein_goal: float = Field(gt=0, le=500)
    kcal_goal: float = Field(gt=0, le=10000)


class TextMealRequest(BaseModel):
    text: str = Field(min_length=2, max_length=500)


class RecipeRequest(BaseModel):
    wish: str = Field(default="", max_length=300)


class CookRecipeRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    ingredients: list[ProductPayload]


class ScanConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    image_type: Literal["fridge", "receipt", "meal"]
    meal_name: str | None = None
    store_name: str | None = None
    total_amount: float | None = None
    items: list[ProductPayload]

    def to_domain(self) -> ScanResult:
        return ScanResult(
            image_type=self.image_type,
            meal_name=self.meal_name,
            store_name=self.store_name,
            total_amount=self.total_amount,
            items=[i.to_domain() for i in self.items],
        )