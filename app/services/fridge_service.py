from app.domain.models import DailyProgress, ExpenseStat, FridgeItem, MealRecord
from app.domain.rules import CATEGORY_META, is_low_stock
from app.ports.repositories import ExpenseRepo, FridgeRepo, MealRepo, UserRepo


class FridgeService:
    def __init__(
        self,
        fridge_repo: FridgeRepo,
        meal_repo: MealRepo,
        expense_repo: ExpenseRepo,
        user_repo: UserRepo,
    ):
        self._fridge_repo = fridge_repo
        self._meal_repo = meal_repo
        self._expense_repo = expense_repo
        self._user_repo = user_repo

    async def get_dashboard(self, user_id: int) -> dict:
        progress = await self._meal_repo.get_today_progress(user_id)
        meals = await self._meal_repo.get_today_meals(user_id)
        fridge = await self._fridge_repo.get_all(user_id)
        stats = await self._expense_repo.get_weekly_stats(user_id)

        return {
            "progress": progress,
            "meals": meals,
            "fridge_count": len(fridge),
            "low_stock_count": sum(1 for i in fridge if is_low_stock(i)),
            "weekly_spent": round(sum(s.spent for s in stats), 2),
        }

    async def get_fridge(self, user_id: int) -> list[FridgeItem]:
        return await self._fridge_repo.get_all(user_id)

    async def update_quantity(
        self, user_id: int, item_id: int, quantity: float
    ) -> tuple[bool, FridgeItem | None]:
        """Возвращает (found, updated_item). Если quantity <= 0 и запись была — (True, None)."""
        if quantity <= 0:
            deleted = await self._fridge_repo.delete(user_id, item_id)
            return deleted, None
        item = await self._fridge_repo.update_quantity(user_id, item_id, quantity)
        return (item is not None), item

    async def delete_item(self, user_id: int, item_id: int) -> bool:
        return await self._fridge_repo.delete(user_id, item_id)

    async def get_today_progress(self, user_id: int) -> DailyProgress:
        return await self._meal_repo.get_today_progress(user_id)

    async def get_today_meals(self, user_id: int) -> list[MealRecord]:
        return await self._meal_repo.get_today_meals(user_id)

    async def delete_today_meal(
        self, user_id: int, meal_id: int
    ) -> DailyProgress | None:
        ok = await self._meal_repo.delete_today_meal(user_id, meal_id)
        if not ok:
            return None
        return await self._meal_repo.get_today_progress(user_id)

    async def get_weekly_stats(self, user_id: int) -> tuple[float, list[dict], list[ExpenseStat]]:
        rows = await self._expense_repo.get_weekly_stats(user_id)
        total = round(sum(r.spent for r in rows), 2)
        breakdown = [
            {
                "category": r.category,
                "label": CATEGORY_META.get(r.category, {"label": r.category})["label"],
                "emoji": CATEGORY_META.get(r.category, {"emoji": "📦"})["emoji"],
                "spent": round(r.spent, 2),
                "pct": round((r.spent / total) * 100) if total > 0 else 0,
            }
            for r in rows
        ]
        return total, breakdown, rows

    async def set_goals(
        self, user_id: int, protein_goal: float, kcal_goal: float
    ) -> None:
        await self._user_repo.set_goals(user_id, protein_goal, kcal_goal)