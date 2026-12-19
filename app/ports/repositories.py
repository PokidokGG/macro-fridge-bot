from typing import Any, Protocol
from app.domain.models import (
    DailyProgress,
    ExpenseStat,
    FridgeItem,
    MealRecord,
    Promo,
    ScanItem,
)


class FridgeRepo(Protocol):
    async def get_all(self, user_id: int) -> list[FridgeItem]: ...
    async def upsert_many(self, user_id: int, items: list[ScanItem]) -> int: ...
    async def deduct_and_log_meal(
        self, user_id: int, items: list[ScanItem], meal_name: str
    ) -> dict[str, float]: ...
    async def update_quantity(
        self, user_id: int, item_id: int, quantity: float
    ) -> FridgeItem | None: ...
    async def delete(self, user_id: int, item_id: int) -> bool: ...


class MealRepo(Protocol):
    async def get_today_progress(self, user_id: int) -> DailyProgress: ...
    async def get_today_meals(self, user_id: int) -> list[MealRecord]: ...
    async def delete_today_meal(self, user_id: int, meal_id: int) -> bool: ...


class UserRepo(Protocol):
    async def set_goals(
        self, user_id: int, protein_goal: float, kcal_goal: float
    ) -> None: ...


class ExpenseRepo(Protocol):
    async def save_receipt(
        self,
        user_id: int,
        store_name: str,
        items: list[ScanItem],
        fallback_total: float | None,
    ) -> None: ...
    async def get_weekly_stats(self, user_id: int) -> list[ExpenseStat]: ...


class PromoRepo(Protocol):
    async def save_all(self, store_name: str, promos: list[Promo]) -> None: ...
    async def get_cached(self, store_name: str, max_age_hours: int) -> list[Promo]: ...


class PendingStateRepo(Protocol):
    async def save(
        self, user_id: int, kind: str, payload: dict[str, Any] | list[Any], ttl_seconds: int
    ) -> None: ...
    async def get(self, user_id: int, kind: str) -> dict[str, Any] | list[Any] | None: ...
    async def pop(self, user_id: int, kind: str) -> dict[str, Any] | list[Any] | None: ...
    async def delete(self, user_id: int, kind: str) -> None: ...