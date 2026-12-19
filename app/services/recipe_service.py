from app.domain.models import DailyProgress, MacroNutrients, Recipe, ScanItem
from app.domain.rules import sum_macros
from app.ports.providers import LLMGateway
from app.ports.repositories import FridgeRepo, MealRepo


class RecipeService:
    def __init__(
        self, llm: LLMGateway, fridge_repo: FridgeRepo, meal_repo: MealRepo
    ):
        self._llm = llm
        self._fridge_repo = fridge_repo
        self._meal_repo = meal_repo

    async def suggest(self, user_id: int, wish: str = "") -> list[Recipe]:
        items = await self._fridge_repo.get_all(user_id)
        if not items:
            return []
        recipes = await self._llm.generate_recipes(items, wish)
        return [
            Recipe(
                title=r.title,
                cook_time_min=r.cook_time_min,
                instructions=r.instructions,
                ingredients=r.ingredients,
                totals=sum_macros(r.ingredients),
            )
            for r in recipes
        ]

    async def cook(
        self, user_id: int, title: str, ingredients: list[ScanItem]
    ) -> tuple[MacroNutrients, DailyProgress]:
        raw_macros = await self._fridge_repo.deduct_and_log_meal(
            user_id, ingredients, title
        )
        progress = await self._meal_repo.get_today_progress(user_id)
        return MacroNutrients(**raw_macros), progress