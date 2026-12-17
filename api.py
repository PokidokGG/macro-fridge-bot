import hashlib
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from db import (
    calc_item_macros,
    deduct_fridge_items,
    delete_fridge_item,
    delete_today_meal,
    get_cached_promos,
    get_fridge_items,
    get_today_meals,
    get_today_progress,
    get_weekly_stats,
    init_db,
    save_promos,
    save_receipt_transactions,
    set_user_goals,
    update_fridge_item_quantity,
    upsert_fridge_items,
)
from vision import DetectedProduct, analyze_photo
from chef import generate_recipes, parse_eaten_text
from promos import STORES, enrich_promos_with_fridge, fetch_store_promos

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DEV_USER_ID = os.getenv("DEV_USER_ID", "").strip()
BASE_DIR = Path(__file__).resolve().parent
WEBAPP_DIR = BASE_DIR / "webapp"

CATEGORY_META = {
    "protein": {"label": "Белок", "emoji": "🥩"},
    "dairy": {"label": "Молочка", "emoji": "🥛"},
    "carbs": {"label": "Крупы и хлеб", "emoji": "🌾"},
    "veggies_fruits": {"label": "Овощи и фрукты", "emoji": "🥦"},
    "fats_sauces": {"label": "Масла и соусы", "emoji": "🥑"},
    "snacks": {"label": "Снеки и сладкое", "emoji": "🍪"},
    "other": {"label": "Прочее", "emoji": "📦"},
}


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_db()
    yield


app = FastAPI(title="MacroFridge API", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEBAPP_DIR), name="static")


def _verify_telegram_init_data(init_data: str) -> dict:
    """Проверяет подпись initData от Telegram (HMAC-SHA256)."""
    if not BOT_TOKEN:
        raise HTTPException(status_code=500, detail="BOT_TOKEN не настроен")

    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        raise HTTPException(status_code=401, detail="Отсутствует hash в initData")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    computed_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(computed_hash, received_hash):
        raise HTTPException(status_code=401, detail="Невалидная подпись Telegram")

    auth_date = int(parsed.get("auth_date", "0") or "0")
    if auth_date and (time.time() - auth_date > 86400 * 3):
        raise HTTPException(status_code=401, detail="Сессия устарела, переоткрой приложение")

    user_json = parsed.get("user")
    if not user_json:
        raise HTTPException(status_code=401, detail="В initData нет данных пользователя")

    return json.loads(user_json)


async def get_current_user(
    x_telegram_init_data: str = Header(default=""),
) -> dict:
    if x_telegram_init_data:
        return _verify_telegram_init_data(x_telegram_init_data)

    # Только для локальной отладки в браузере (если явно задан DEV_USER_ID в .env)
    if DEV_USER_ID.isdigit():
        return {"id": int(DEV_USER_ID), "first_name": "Dev", "photo_url": None}

    raise HTTPException(status_code=401, detail="Открой приложение внутри Telegram")


def _build_scan_preview(scan_data: dict, existing_items: list[dict]) -> dict:
    existing_map = {
        i["canonical_name"].strip().lower(): i for i in existing_items
    }
    img_type = scan_data["image_type"]
    totals = {"kcal": 0.0, "protein": 0.0, "fat": 0.0, "carbs": 0.0}
    enriched_items = []

    for raw in scan_data.get("items", []):
        item = dict(raw)
        key = item["canonical_name"].strip().lower()
        existing = existing_map.get(key)
        macros = calc_item_macros(item)

        if item.get("is_food", True):
            for k in totals:
                totals[k] += macros[k]

        if existing:
            old_qty = float(existing["quantity"])
            delta = float(item["quantity"])
            item["in_fridge"] = True
            item["existing_qty"] = round(old_qty, 1)
            item["projected_qty"] = round(
                max(0.0, old_qty - delta) if img_type == "meal" else old_qty + delta, 1
            )
        else:
            item["in_fridge"] = False
            item["existing_qty"] = 0.0
            item["projected_qty"] = round(float(item["quantity"]), 1)

        item["macros"] = macros
        enriched_items.append(item)

    return {
        "image_type": img_type,
        "meal_name": scan_data.get("meal_name"),
        "store_name": scan_data.get("store_name"),
        "total_amount": scan_data.get("total_amount"),
        "items": enriched_items,
        "total_macros": {k: round(v, 1) for k, v in totals.items()},
    }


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
    ingredients: list[DetectedProduct]


class ScanConfirmRequest(BaseModel):
    image_type: Literal["fridge", "receipt", "meal"]
    meal_name: str | None = None
    store_name: str | None = None
    total_amount: float | None = None
    items: list[DetectedProduct]


@app.get("/")
async def serve_index():
    return FileResponse(WEBAPP_DIR / "index.html")


@app.get("/api/dashboard")
async def api_dashboard(user: dict = Depends(get_current_user)):
    uid = user["id"]
    progress = await get_today_progress(uid)
    meals = await get_today_meals(uid)
    fridge = await get_fridge_items(uid)
    stats = await get_weekly_stats(uid)

    low_stock = sum(
        1
        for i in fridge
        if (i["unit"] == "pcs" and i["quantity"] <= 4)
        or (i["unit"] in ("g", "ml") and i["quantity"] <= 250)
    )
    return {
        "user": {
            "id": uid,
            "first_name": user.get("first_name") or "Атлет",
            "photo_url": user.get("photo_url"),
        },
        "progress": progress,
        "meals": meals,
        "fridge_count": len(fridge),
        "low_stock_count": low_stock,
        "weekly_spent": round(sum(r["spent"] for r in stats), 2),
    }


@app.get("/api/fridge")
async def api_fridge(user: dict = Depends(get_current_user)):
    items = await get_fridge_items(user["id"])
    return {"items": items, "categories": CATEGORY_META}


@app.patch("/api/fridge/{item_id}")
async def api_update_fridge(
    item_id: int,
    payload: FridgeQtyUpdate,
    user: dict = Depends(get_current_user),
):
    result = await update_fridge_item_quantity(user["id"], item_id, payload.quantity)
    if result is None:
        raise HTTPException(status_code=404, detail="Продукт не найден")
    return result


@app.delete("/api/fridge/{item_id}")
async def api_delete_fridge(item_id: int, user: dict = Depends(get_current_user)):
    ok = await delete_fridge_item(user["id"], item_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Продукт не найден")
    return {"deleted": True, "id": item_id}


@app.delete("/api/meals/{meal_id}")
async def api_delete_meal(meal_id: int, user: dict = Depends(get_current_user)):
    ok = await delete_today_meal(user["id"], meal_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    progress = await get_today_progress(user["id"])
    return {"deleted": True, "progress": progress}


@app.post("/api/scan")
async def api_scan_photo(
    file: UploadFile = File(...),
    caption: str = Form(default=""),
    user: dict = Depends(get_current_user),
):
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Пустой файл")
    if len(raw_bytes) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Файл больше 15 МБ")

    try:
        existing_items = await get_fridge_items(user["id"])
        scan_data = await analyze_photo(raw_bytes, existing_items, caption.strip() or None)
        if not scan_data.get("items"):
            raise HTTPException(status_code=422, detail="Не удалось распознать продукты на фото")
        return _build_scan_preview(scan_data, existing_items)
    except HTTPException:
        raise
    except Exception as e:
        logging.exception("Ошибка анализа фото в Mini App")
        raise HTTPException(status_code=500, detail=f"Ошибка распознавания: {e}")


@app.post("/api/meal/text")
async def api_meal_text(
    payload: TextMealRequest,
    user: dict = Depends(get_current_user),
):
    try:
        existing_items = await get_fridge_items(user["id"])
        parsed = await parse_eaten_text(payload.text, existing_items)
        if not parsed.get("items"):
            raise HTTPException(status_code=422, detail="Не понял, какие продукты списать")
        scan_data = {
            "image_type": "meal",
            "meal_name": parsed.get("meal_name") or "Приём пищи",
            "items": parsed["items"],
        }
        return _build_scan_preview(scan_data, existing_items)
    except HTTPException:
        raise
    except Exception as e:
        logging.exception("Ошибка разбора текста в Mini App")
        raise HTTPException(status_code=500, detail=f"Ошибка разбора: {e}")


@app.post("/api/scan/confirm")
async def api_scan_confirm(
    payload: ScanConfirmRequest,
    user: dict = Depends(get_current_user),
):
    uid = user["id"]
    items = [i.model_dump() for i in payload.items]

    if payload.image_type == "meal":
        macros = await deduct_fridge_items(uid, items, payload.meal_name or "Приём пищи")
        progress = await get_today_progress(uid)
        return {"status": "meal_logged", "macros": macros, "progress": progress}

    food_items = [i for i in items if i.get("is_food", True)]
    await upsert_fridge_items(uid, food_items)

    if payload.image_type == "receipt":
        await save_receipt_transactions(
            uid, payload.store_name or "Магазин", items, payload.total_amount
        )
        return {"status": "receipt_saved", "added_count": len(food_items)}

    return {"status": "fridge_updated", "added_count": len(food_items)}


@app.post("/api/recipes")
async def api_recipes(
    payload: RecipeRequest,
    user: dict = Depends(get_current_user),
):
    items = await get_fridge_items(user["id"])
    if not items:
        raise HTTPException(status_code=422, detail="Холодильник пуст — сначала отсканируй продукты")

    try:
        recipes = await generate_recipes(items, payload.wish)
        for rec in recipes:
            totals = {"kcal": 0.0, "protein": 0.0, "fat": 0.0, "carbs": 0.0}
            for ing in rec["ingredients"]:
                m = calc_item_macros(ing)
                for k in totals:
                    totals[k] += m[k]
            rec["totals"] = {k: round(v, 1) for k, v in totals.items()}
        return {"recipes": recipes}
    except Exception as e:
        logging.exception("Ошибка генерации рецептов в Mini App")
        raise HTTPException(status_code=500, detail=f"Не удалось собрать рецепты: {e}")


@app.post("/api/recipes/cook")
async def api_cook_recipe(
    payload: CookRecipeRequest,
    user: dict = Depends(get_current_user),
):
    macros = await deduct_fridge_items(
        user["id"], [i.model_dump() for i in payload.ingredients], payload.title
    )
    progress = await get_today_progress(user["id"])
    return {"macros": macros, "progress": progress}


@app.get("/api/promos")
async def api_promos(
    store: str = "biedronka",
    refresh: bool = False,
    user: dict = Depends(get_current_user),
):
    if store not in STORES:
        raise HTTPException(status_code=404, detail="Магазин не найден")

    store_cfg = STORES[store]
    fridge = await get_fridge_items(user["id"])
    promos = []
    from_cache = False

    if not refresh:
        promos = await get_cached_promos(store_cfg["name"], max_age_hours=12)
        if promos:
            from_cache = True

    if not promos:
        try:
            promos = await fetch_store_promos(store)
            if promos:
                await save_promos(promos, store_cfg["name"])
        except Exception as e:
            logging.exception(f"Ошибка загрузки акций {store_cfg['name']}")
            raise HTTPException(status_code=500, detail=f"Ошибка парсера {store_cfg['name']}: {e}")

    enriched = enrich_promos_with_fridge(promos, fridge)
    stores_list = [
        {"key": k, "name": v["name"], "emoji": v["emoji"]}
        for k, v in STORES.items()
    ]
    return {
        "stores": stores_list,
        "active_store": store,
        "store_name": store_cfg["name"],
        "leaflet_id": enriched[0].get("leaflet_id") if enriched else None,
        "from_cache": from_cache,
        "promos": enriched,
    }


@app.get("/api/stats")
async def api_stats(user: dict = Depends(get_current_user)):
    uid = user["id"]
    rows = await get_weekly_stats(uid)
    progress = await get_today_progress(uid)
    total = round(sum(r["spent"] for r in rows), 2)
    categories = [
        {
            "category": r["category"],
            "label": CATEGORY_META.get(r["category"], {"label": r["category"]})["label"],
            "emoji": CATEGORY_META.get(r["category"], {"emoji": "📦"})["emoji"],
            "spent": round(r["spent"], 2),
            "pct": round((r["spent"] / total) * 100) if total > 0 else 0,
        }
        for r in rows
    ]
    return {
        "total": total,
        "categories": categories,
        "goals": {
            "protein_goal": progress["protein_goal"],
            "kcal_goal": progress["kcal_goal"],
        },
    }


@app.put("/api/goals")
async def api_update_goals(
    payload: GoalUpdate,
    user: dict = Depends(get_current_user),
):
    await set_user_goals(user["id"], payload.protein_goal, payload.kcal_goal)
    return {
        "protein_goal": payload.protein_goal,
        "kcal_goal": payload.kcal_goal,
    }