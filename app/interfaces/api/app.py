from contextlib import asynccontextmanager
import logging
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings
from app.container import AppContainer, build_container
from app.domain.rules import CATEGORY_META
from app.interfaces.api.auth import TelegramAuthVerifier
from app.interfaces.api.schemas import (
    CookRecipeRequest,
    FridgeQtyUpdate,
    GoalUpdate,
    RecipeRequest,
    ScanConfirmRequest,
    TextMealRequest,
)

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    container: AppContainer | None = None,
) -> FastAPI:
    cfg = settings or (container.settings if container else Settings.from_env())
    ctx = container or build_container(cfg)
    verifier = TelegramAuthVerifier(cfg)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await ctx.db.init()
        yield

    app = FastAPI(title="MacroFridge API", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=cfg.webapp_dir), name="static")

    async def current_user(x_telegram_init_data: str = Header(default="")) -> dict:
        return verifier.verify(x_telegram_init_data)

    @app.get("/")
    async def serve_index():
        return FileResponse(cfg.webapp_dir / "index.html")

    @app.get("/api/dashboard")
    async def api_dashboard(user: dict = Depends(current_user)):
        data = await ctx.fridge_service.get_dashboard(user["id"])
        return {
            "user": {
                "id": user["id"],
                "first_name": user.get("first_name") or "Атлет",
                "photo_url": user.get("photo_url"),
            },
            "progress": data["progress"].to_dict(),
            "meals": [m.to_dict() for m in data["meals"]],
            "fridge_count": data["fridge_count"],
            "low_stock_count": data["low_stock_count"],
            "weekly_spent": data["weekly_spent"],
        }

    @app.get("/api/fridge")
    async def api_fridge(user: dict = Depends(current_user)):
        items = await ctx.fridge_service.get_fridge(user["id"])
        return {
            "items": [i.to_dict() for i in items],
            "categories": {
                k: {"label": v["label"], "emoji": v["emoji"]}
                for k, v in CATEGORY_META.items()
            },
        }

    @app.patch("/api/fridge/{item_id}")
    async def api_update_fridge(
        item_id: int, payload: FridgeQtyUpdate, user: dict = Depends(current_user)
    ):
        found, updated = await ctx.fridge_service.update_quantity(
            user["id"], item_id, payload.quantity
        )
        if not found:
            raise HTTPException(status_code=404, detail="Продукт не найден")
        if updated is None:
            return {"deleted": True, "id": item_id}
        return updated.to_dict()

    @app.delete("/api/fridge/{item_id}")
    async def api_delete_fridge(item_id: int, user: dict = Depends(current_user)):
        ok = await ctx.fridge_service.delete_item(user["id"], item_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Продукт не найден")
        return {"deleted": True, "id": item_id}

    @app.delete("/api/meals/{meal_id}")
    async def api_delete_meal(meal_id: int, user: dict = Depends(current_user)):
        progress = await ctx.fridge_service.delete_today_meal(user["id"], meal_id)
        if progress is None:
            raise HTTPException(status_code=404, detail="Запись не найдена")
        return {"deleted": True, "progress": progress.to_dict()}

    @app.post("/api/scan")
    async def api_scan_photo(
        file: UploadFile = File(...),
        caption: str = Form(default=""),
        user: dict = Depends(current_user),
    ):
        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Пустой файл")
        if len(raw_bytes) > 15 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="Файл больше 15 МБ")
        try:
            scan, preview = await ctx.scan_service.preview_photo(
                user["id"], raw_bytes, caption.strip() or None
            )
            if not scan.items:
                raise HTTPException(status_code=422, detail="Не удалось распознать продукты на фото")
            return preview.to_api_dict()
        except HTTPException:
            raise
        except Exception:
            logger.exception("Ошибка анализа фото в Mini App")
            raise HTTPException(status_code=500, detail="Не удалось обработать фото, попробуй ещё раз")

    @app.post("/api/meal/text")
    async def api_meal_text(payload: TextMealRequest, user: dict = Depends(current_user)):
        try:
            scan, preview = await ctx.scan_service.preview_text_meal(user["id"], payload.text)
            if not scan.items:
                raise HTTPException(status_code=422, detail="Не понял, какие продукты списать")
            return preview.to_api_dict()
        except HTTPException:
            raise
        except Exception:
            logger.exception("Ошибка разбора текста в Mini App")
            raise HTTPException(status_code=500, detail="Не удалось разобрать сообщение")

    @app.post("/api/scan/confirm")
    async def api_scan_confirm(payload: ScanConfirmRequest, user: dict = Depends(current_user)):
        outcome = await ctx.scan_service.confirm(user["id"], payload.to_domain())
        return outcome.to_api_dict()

    @app.post("/api/recipes")
    async def api_recipes(payload: RecipeRequest, user: dict = Depends(current_user)):
        try:
            fridge = await ctx.fridge_service.get_fridge(user["id"])
            if not fridge:
                raise HTTPException(
                    status_code=422, detail="Холодильник пуст — сначала отсканируй продукты"
                )
            recipes = await ctx.recipe_service.suggest(user["id"], payload.wish)
            return {"recipes": [r.to_dict() for r in recipes]}
        except HTTPException:
            raise
        except Exception:
            logger.exception("Ошибка генерации рецептов в Mini App")
            raise HTTPException(status_code=500, detail="Не удалось подобрать рецепты")

    @app.post("/api/recipes/cook")
    async def api_cook_recipe(payload: CookRecipeRequest, user: dict = Depends(current_user)):
        macros, progress = await ctx.recipe_service.cook(
            user["id"], payload.title, [i.to_domain() for i in payload.ingredients]
        )
        return {"macros": macros.to_dict(), "progress": progress.to_dict()}

    @app.get("/api/promos")
    async def api_promos(
        store: str = "biedronka",
        refresh: bool = False,
        user: dict = Depends(current_user),
    ):
        try:
            result = await ctx.promo_service.get_promos(user["id"], store, refresh=refresh)
            return result.to_api_dict()
        except KeyError:
            raise HTTPException(status_code=404, detail="Магазин не найден")
        except Exception:
            logger.exception("Ошибка загрузки акций для %s", store)
            raise HTTPException(status_code=500, detail="Не удалось обновить скидки, попробуй позже")

    @app.get("/api/stats")
    async def api_stats(user: dict = Depends(current_user)):
        total, categories, _ = await ctx.fridge_service.get_weekly_stats(user["id"])
        progress = await ctx.fridge_service.get_today_progress(user["id"])
        return {
            "total": total,
            "categories": categories,
            "goals": {
                "protein_goal": progress.protein_goal,
                "kcal_goal": progress.kcal_goal,
            },
        }

    @app.put("/api/goals")
    async def api_update_goals(payload: GoalUpdate, user: dict = Depends(current_user)):
        await ctx.fridge_service.set_goals(
            user["id"], payload.protein_goal, payload.kcal_goal
        )
        return {
            "protein_goal": payload.protein_goal,
            "kcal_goal": payload.kcal_goal,
        }

    return app