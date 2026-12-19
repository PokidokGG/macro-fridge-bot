from dataclasses import dataclass

from app.config import Settings
from app.infrastructure.db.repositories import (
    SQLiteExpenseRepo,
    SQLiteFridgeRepo,
    SQLiteMealRepo,
    SQLitePendingStateRepo,
    SQLitePromoRepo,
    SQLiteUserRepo,
)
from app.infrastructure.db.sqlite_db import SQLiteDatabase
from app.infrastructure.llm.gemini_gateway import GeminiLLMGateway, GeminiPromoExtractor
from app.infrastructure.scrapers.blix import PromoProviderFactory
from app.services.fridge_service import FridgeService
from app.services.promo_service import PromoService
from app.services.recipe_service import RecipeService
from app.services.scan_service import (
    FridgeScanStrategy,
    MealScanStrategy,
    ReceiptScanStrategy,
    ScanService,
)


@dataclass(frozen=True)
class AppContainer:
    settings: Settings
    db: SQLiteDatabase
    pending_repo: SQLitePendingStateRepo
    fridge_service: FridgeService
    scan_service: ScanService
    recipe_service: RecipeService
    promo_service: PromoService


def build_container(settings: Settings | None = None) -> AppContainer:
    cfg = settings or Settings.from_env()
    db = SQLiteDatabase(cfg.db_path)

    user_repo = SQLiteUserRepo(db)
    fridge_repo = SQLiteFridgeRepo(db)
    meal_repo = SQLiteMealRepo(db)
    expense_repo = SQLiteExpenseRepo(db)
    promo_repo = SQLitePromoRepo(db)
    pending_repo = SQLitePendingStateRepo(db)

    llm = GeminiLLMGateway()
    promo_registry = PromoProviderFactory(GeminiPromoExtractor())

    strategies = {
        "meal": MealScanStrategy(fridge_repo, meal_repo),
        "fridge": FridgeScanStrategy(fridge_repo),
        "receipt": ReceiptScanStrategy(fridge_repo, expense_repo),
    }

    return AppContainer(
        settings=cfg,
        db=db,
        pending_repo=pending_repo,
        fridge_service=FridgeService(fridge_repo, meal_repo, expense_repo, user_repo),
        scan_service=ScanService(llm, fridge_repo, strategies),
        recipe_service=RecipeService(llm, fridge_repo, meal_repo),
        promo_service=PromoService(
            promo_repo, fridge_repo, promo_registry, cache_hours=cfg.promo_cache_hours
        ),
    )