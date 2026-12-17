import asyncio
import html
import logging
import os
from dotenv import load_dotenv

load_dotenv()

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
    MenuButtonWebApp,
)
from db import (
    init_db,
    calc_item_macros,
    upsert_fridge_items,
    deduct_fridge_items,
    get_fridge_items,
    get_today_progress,
    set_user_goals,
    save_receipt_transactions,
    get_weekly_stats,
    save_promos,
    get_cached_promos,
)
from vision import analyze_photo
from chef import parse_eaten_text, generate_recipes
from promos import (
    STORES,
    fetch_store_promos,
    format_promos_message,
    build_promos_keyboard,
)

logging.basicConfig(level=logging.INFO)

WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
bot = Bot(token=os.getenv("BOT_TOKEN"))
dp = Dispatcher()

PENDING_SCANS: dict[int, dict] = {}
PENDING_RECIPES: dict[int, list[dict]] = {}

CATEGORY_LABELS = {
    "protein": "🥩 Белок (мясо/рыба/яйца)",
    "dairy": "🥛 Молочка",
    "carbs": "🌾 Крупы и хлеб",
    "veggies_fruits": "🥦 Овощи и фрукты",
    "fats_sauces": "🥑 Масла и соусы",
    "snacks": "🍪 Снеки и сладкое",
    "other": "📦 Прочее",
}


def format_progress_text(progress: dict) -> str:
    p_pct = min(100, int((progress["protein"] / max(1, progress["protein_goal"])) * 100))
    return (
        f"📊 <b>Прогресс за сегодня:</b>\n"
        f"• Белок: <b>{progress['protein']:.1f} / {progress['protein_goal']:.0f} г</b> ({p_pct}%)\n"
        f"• Калории: <b>{progress['kcal']:.0f} / {progress['kcal_goal']:.0f} ккал</b> "
        f"(Ж: {progress['fat']:.0f}г | У: {progress['carbs']:.0f}г)"
    )


def get_webapp_keyboard() -> InlineKeyboardMarkup | None:
    if not WEBAPP_URL.startswith("https://"):
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Открыть MacroFridge",
                    web_app=WebAppInfo(url=WEBAPP_URL),
                )
            ]
        ]
    )


@dp.message(Command("start"))
async def cmd_start(message: Message):
    kb = get_webapp_keyboard()
    await message.answer(
        "Привет! Я <b>MacroFridge</b> — твой умный холодильник и трекер белка.\n\n"
        "📸 <b>Отправь любое фото прямо сюда или в мини-приложение:</b>\n"
        "• <b>Чек из магазина</b> → расшифрую товары, солью с остатками и запишу траты\n"
        "• <b>Полки холодильника</b> → добавлю продукты в запасы\n"
        "• <b>Тарелку с готовой едой</b> → спишу ингредиенты и запишу белок\n\n"
        "✍️ <b>Или просто напиши текстом:</b>\n"
        "<i>«съел 3 яйца и 150г куриного филе»</i>\n\n"
        "<b>Команды:</b>\n"
        "/fridge — остатки в холодильнике\n"
        "/recipe — подобрать рецепт из того, что есть дома\n"
        "/today — съеденный белок и калории за сегодня\n"
        "/goal 160 2500 — задать цель (белок в граммах и ккал)\n"
        "/stats — расходы на еду за неделю\n"
        "/promos — скидки на белок в Biedronka и Lidl",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.message(Command("fridge"))
async def cmd_fridge(message: Message):
    items = await get_fridge_items(message.from_user.id)
    if not items:
        await message.answer("Холодильник пока пуст. Скинь фото продуктов или чека!")
        return

    lines = ["🧊 <b>Твой виртуальный холодильник:</b>\n"]
    for item in items:
        name = html.escape(item["canonical_name"])
        lines.append(
            f"• <b>{name}</b> — {item['quantity']:.0f} {item['unit']} "
            f"(Б: {item['protein_100g']:.1f}г)"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(Command("today"))
async def cmd_today(message: Message):
    progress = await get_today_progress(message.from_user.id)
    await message.answer(format_progress_text(progress), parse_mode="HTML")


@dp.message(Command("goal"))
async def cmd_goal(message: Message):
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer(
            "Укажи норму белка (г) и калорий через пробел.\nПример: <code>/goal 160 2500</code>",
            parse_mode="HTML",
        )
        return
    try:
        protein = float(parts[1])
        kcal = float(parts[2])
        await set_user_goals(message.from_user.id, protein, kcal)
        await message.answer(
            f"🎯 Новая дневная цель сохранена: <b>{protein:.0f} г белка</b> и <b>{kcal:.0f} ккал</b>.",
            parse_mode="HTML",
        )
    except ValueError:
        await message.answer("Нужно ввести два числа, например: <code>/goal 160 2500</code>", parse_mode="HTML")


@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    stats = await get_weekly_stats(message.from_user.id)
    if not stats:
        await message.answer("За последние 7 дней чеков ещё не было. Отправь фото чека!")
        return

    total = sum(row["spent"] for row in stats)
    lines = ["💸 <b>Расходы за последние 7 дней:</b>\n"]
    for row in stats:
        label = CATEGORY_LABELS.get(row["category"], row["category"])
        lines.append(f"• {label}: <b>{row['spent']:.2f} zł</b>")
    lines.append(f"\n<b>Итого:</b> {total:.2f} zł")
    await message.answer("\n".join(lines), parse_mode="HTML")


async def show_store_promos(
    message: Message,
    user_id: int,
    store_key: str = "biedronka",
    force_refresh: bool = False,
    edit_existing: bool = False,
):
    store = STORES[store_key]
    kb = build_promos_keyboard(store_key)
    fridge_items = await get_fridge_items(user_id)

    if not force_refresh:
        cached = await get_cached_promos(store["name"], max_age_hours=12)
        if cached:
            text = format_promos_message(store_key, cached, fridge_items)
            if edit_existing:
                await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
            else:
                await message.answer(text, reply_markup=kb, parse_mode="HTML")
            return

    loading_text = f"{store['emoji']} Проверяю свежие газетки {store['name']}..."
    if edit_existing:
        await message.edit_text(loading_text)
        target_msg = message
    else:
        target_msg = await message.answer(loading_text)

    try:
        fresh = await fetch_store_promos(store_key)
        if fresh:
            await save_promos(fresh, store["name"])
        text = format_promos_message(store_key, fresh, fridge_items)
        await target_msg.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception as e:
        logging.exception(f"Ошибка при загрузке акций {store['name']}")
        await target_msg.edit_text(f"Не удалось загрузить акции {store['name']}: {e}")


@dp.message(Command("promos"))
async def cmd_promos(message: Message):
    await show_store_promos(message, message.from_user.id, store_key="biedronka")


@dp.callback_query(F.data.startswith("promo_store:"))
async def switch_promo_store_callback(callback: CallbackQuery):
    store_key = callback.data.split(":", 1)[1]
    if store_key not in STORES:
        await callback.answer("Магазин не найден")
        return
    await callback.answer()
    await show_store_promos(
        callback.message,
        callback.from_user.id,
        store_key=store_key,
        force_refresh=False,
        edit_existing=True,
    )


@dp.callback_query(F.data.startswith("promo_refresh:"))
async def refresh_promos_callback(callback: CallbackQuery):
    store_key = callback.data.split(":", 1)[1]
    if store_key not in STORES:
        await callback.answer("Магазин не найден")
        return
    await callback.answer("Обновляю скидки...")
    await show_store_promos(
        callback.message,
        callback.from_user.id,
        store_key=store_key,
        force_refresh=True,
        edit_existing=True,
    )


@dp.message(Command("recipe"))
async def cmd_recipe(message: Message):
    user_id = message.from_user.id
    items = await get_fridge_items(user_id)
    if not items:
        await message.answer("В холодильнике пусто — сначала сфоткай продукты или чек!")
        return

    user_wish = (message.text or "").replace("/recipe", "", 1).strip()
    wait_msg = await message.answer("👨‍🍳 Подбираю рецепты из твоих остатков...")

    try:
        recipes = await generate_recipes(items, user_wish)
        if not recipes:
            await wait_msg.edit_text("Не удалось составить рецепт из текущих продуктов.")
            return

        PENDING_RECIPES[user_id] = recipes
        lines = ["👨‍🍳 <b>Вот что можно приготовить прямо сейчас:</b>\n"]
        buttons = []

        for idx, rec in enumerate(recipes):
            title = html.escape(rec["title"])
            instr = html.escape(rec["instructions"])
            total_kcal = 0.0
            total_prot = 0.0
            ing_strings = []

            for ing in rec["ingredients"]:
                m = calc_item_macros(ing)
                total_kcal += m["kcal"]
                total_prot += m["protein"]
                ing_strings.append(
                    f"{html.escape(ing['canonical_name'])} ({ing['quantity']:.0f} {ing['unit']})"
                )

            lines.append(
                f"<b>{idx + 1}. {title}</b> (~{rec['cook_time_min']} мин | "
                f"<b>{total_prot:.0f}г белка</b>, {total_kcal:.0f} ккал)\n"
                f"<i>Ингредиенты:</i> {', '.join(ing_strings)}\n"
                f"<i>Как готовить:</i> {instr}\n"
            )
            buttons.append(
                [
                    InlineKeyboardButton(
                        text=f"🍳 Приготовил и съел №{idx + 1}",
                        callback_data=f"cook_recipe:{idx}",
                    )
                ]
            )

        kb = InlineKeyboardMarkup(inline_keyboard=buttons)
        await wait_msg.edit_text("\n".join(lines), reply_markup=kb, parse_mode="HTML")

    except Exception as e:
        logging.exception("Ошибка генерации рецепта")
        await wait_msg.edit_text(f"Не удалось сгенерировать рецепт: {e}")


@dp.callback_query(F.data.startswith("cook_recipe:"))
async def cook_recipe_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    idx = int(callback.data.split(":")[1])
    recipes = PENDING_RECIPES.get(user_id)

    if not recipes or idx >= len(recipes):
        await callback.answer("Рецепт устарел, вызови /recipe заново.", show_alert=True)
        return

    chosen = recipes[idx]
    meal_macros = await deduct_fridge_items(
        user_id=user_id,
        items=chosen["ingredients"],
        meal_name=chosen["title"],
    )
    PENDING_RECIPES.pop(user_id, None)
    progress = await get_today_progress(user_id)

    await callback.message.edit_text(
        f"✅ Списал ингредиенты для <b>«{html.escape(chosen['title'])}»</b>!\n"
        f"Записано: <b>+{meal_macros['protein']:.1f} г белка</b> ({meal_macros['kcal']:.0f} ккал)\n\n"
        f"{format_progress_text(progress)}",
        parse_mode="HTML",
    )
    await callback.answer()


def build_meal_preview(meal_name: str, items: list[dict], existing_map: dict) -> str:
    total_kcal = 0.0
    total_prot = 0.0
    lines = [f"🍽 <b>Блюдо: {html.escape(meal_name)}</b>\n<i>Спишу из холодильника:</i>\n"]

    for item in items:
        m = calc_item_macros(item)
        total_kcal += m["kcal"]
        total_prot += m["protein"]

        name = html.escape(item["canonical_name"])
        name_key = item["canonical_name"].strip().lower()

        if name_key in existing_map:
            old_qty = existing_map[name_key]["quantity"]
            new_qty = max(0.0, old_qty - item["quantity"])
            lines.append(
                f"• <b>{name}</b>: -{item['quantity']:.0f} {item['unit']} "
                f"<i>(останется {new_qty:.0f} {item['unit']})</i>"
            )
        else:
            lines.append(
                f"• <b>{name}</b>: ~{item['quantity']:.0f} {item['unit']} "
                f"<i>(в холодильнике не числится, учту только КБЖВ)</i>"
            )

    lines.append(
        f"\n🔥 Итого за приём: <b>{total_prot:.1f} г белка</b> | <b>{total_kcal:.0f} ккал</b>"
    )
    return "\n".join(lines)


@dp.message(F.photo | F.document)
async def handle_image(message: Message):
    if message.document:
        filename = (message.document.file_name or "").lower()
        if not filename.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
            await message.answer("Пожалуйста, отправь изображение (JPG, PNG или HEIC).")
            return
        file_id = message.document.file_id
    else:
        file_id = message.photo[-1].file_id

    wait_msg = await message.answer("🔍 Анализирую фото...")

    try:
        tg_file = await bot.get_file(file_id)
        file_io = await bot.download_file(tg_file.file_path)
        raw_bytes = file_io.read()

        existing_items = await get_fridge_items(message.from_user.id)
        existing_map = {
            item["canonical_name"].strip().lower(): item for item in existing_items
        }

        scan_data = await analyze_photo(
            raw_bytes=raw_bytes,
            existing_items=existing_items,
            caption=message.caption,
        )
        items = scan_data.get("items", [])

        if not items:
            await wait_msg.edit_text("Не удалось распознать продукты или блюдо на фото.")
            return

        PENDING_SCANS[message.from_user.id] = scan_data
        img_type = scan_data["image_type"]

        if img_type == "meal":
            meal_name = scan_data.get("meal_name") or "Приготовленное блюдо"
            text = build_meal_preview(meal_name, items, existing_map)
            btn_text = "✅ Съел (списать и записать белок)"
        else:
            if img_type == "receipt":
                store = html.escape(scan_data.get("store_name") or "Магазин")
                total_str = (
                    f" ({scan_data['total_amount']:.2f} zł)"
                    if scan_data.get("total_amount")
                    else ""
                )
                lines = [f"🧾 <b>Чек: {store}{total_str}</b>\n"]
            else:
                lines = ["🧊 <b>Нашел на фото:</b>\n"]

            non_food_count = 0
            for item in items:
                if not item.get("is_food", True):
                    non_food_count += 1
                    continue

                name = html.escape(item["canonical_name"])
                name_key = item["canonical_name"].strip().lower()
                price_tag = f" — <b>{item['price']:.2f} zł</b>" if item.get("price") else ""

                if name_key in existing_map:
                    old_qty = existing_map[name_key]["quantity"]
                    new_qty = old_qty + item["quantity"]
                    lines.append(
                        f"• <b>{name}</b>: +{item['quantity']:.0f} {item['unit']} "
                        f"<i>(было {old_qty:.0f} → станет {new_qty:.0f} {item['unit']})</i>"
                        f"{price_tag}"
                    )
                else:
                    lines.append(
                        f"• <b>{name}</b> — {item['quantity']:.0f} {item['unit']} "
                        f"(Б: {item['protein_100g']:.1f}г){price_tag}"
                    )

            if non_food_count:
                lines.append(
                    f"\n<i>Несъедобных позиций: {non_food_count} — учту в расходах, не добавлю в холодильник.</i>"
                )

            text = "\n".join(lines)
            btn_text = (
                "✅ Сохранить покупки и расходы"
                if img_type == "receipt"
                else "➕ Добавить в холодильник"
            )

        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text=btn_text, callback_data="confirm_scan"),
                    InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_scan"),
                ]
            ]
        )
        await wait_msg.edit_text(text, reply_markup=kb, parse_mode="HTML")

    except Exception as e:
        logging.exception("Ошибка при обработке фото")
        await wait_msg.edit_text(f"Произошла ошибка при обработке фото: {e}")


@dp.message(F.text)
async def handle_eaten_text(message: Message):
    text_input = (message.text or "").strip()
    if not text_input or text_input.startswith("/"):
        return

    wait_msg = await message.answer("🧮 Считаю КБЖВ и сверяю с холодильником...")

    try:
        existing_items = await get_fridge_items(message.from_user.id)
        existing_map = {
            item["canonical_name"].strip().lower(): item for item in existing_items
        }

        parsed = await parse_eaten_text(text_input, existing_items)
        items = parsed.get("items", [])

        if not items:
            await wait_msg.edit_text(
                "Не понял, какие продукты списать. Напиши, например: <i>«съел 3 яйца и 150г куриного филе»</i>.",
                parse_mode="HTML",
            )
            return

        meal_name = parsed.get("meal_name") or "Перекус"
        PENDING_SCANS[message.from_user.id] = {
            "image_type": "meal",
            "meal_name": meal_name,
            "items": items,
        }

        preview = build_meal_preview(meal_name, items, existing_map)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Подтвердить списание",
                        callback_data="confirm_scan",
                    ),
                    InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_scan"),
                ]
            ]
        )
        await wait_msg.edit_text(preview, reply_markup=kb, parse_mode="HTML")

    except Exception as e:
        logging.exception("Ошибка при разборе текста")
        await wait_msg.edit_text(f"Ошибка при разборе сообщения: {e}")


@dp.callback_query(F.data == "confirm_scan")
async def confirm_scan_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    scan_data = PENDING_SCANS.pop(user_id, None)

    if not scan_data:
        await callback.answer("Данные устарели, повтори действие.", show_alert=True)
        return

    items = scan_data.get("items", [])
    img_type = scan_data["image_type"]

    if img_type == "meal":
        meal_name = scan_data.get("meal_name") or "Приём пищи"
        meal_macros = await deduct_fridge_items(user_id, items, meal_name)
        progress = await get_today_progress(user_id)

        await callback.message.edit_text(
            f"✅ Списал продукты из холодильника!\n"
            f"Записано: <b>+{meal_macros['protein']:.1f} г белка</b> ({meal_macros['kcal']:.0f} ккал)\n\n"
            f"{format_progress_text(progress)}",
            parse_mode="HTML",
        )
        await callback.answer()
        return

    food_items = [i for i in items if i.get("is_food", True)]
    await upsert_fridge_items(user_id, food_items)

    if img_type == "receipt":
        await save_receipt_transactions(
            user_id=user_id,
            store_name=scan_data.get("store_name"),
            items=items,
            fallback_total=scan_data.get("total_amount"),
        )
        await callback.message.edit_text(
            f"🧾 Обновил <b>{len(food_items)}</b> продуктов в холодильнике и записал чек в расходы!\n"
            "Проверить остатки: /fridge | Расходы: /stats",
            parse_mode="HTML",
        )
    else:
        await callback.message.edit_text(
            f"🧊 Добавил <b>{len(food_items)}</b> позиций в холодильник!\n"
            "Посмотреть все запасы: /fridge",
            parse_mode="HTML",
        )
    await callback.answer()


@dp.callback_query(F.data == "cancel_scan")
async def cancel_scan_callback(callback: CallbackQuery):
    PENDING_SCANS.pop(callback.from_user.id, None)
    await callback.message.edit_text("Отменено.")
    await callback.answer()


async def main():
    await init_db()
    if WEBAPP_URL.startswith("https://"):
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(
                text="MacroFridge",
                web_app=WebAppInfo(url=WEBAPP_URL),
            )
        )
        logging.info(f"Mini App привязано к кнопке меню: {WEBAPP_URL}")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())