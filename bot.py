import asyncio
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
)
from db import (
    init_db,
    upsert_fridge_items,
    get_fridge_items,
    save_receipt_transactions,
    get_weekly_stats,
)
from vision import analyze_photo

logging.basicConfig(level=logging.INFO)

bot = Bot(token=os.getenv("BOT_TOKEN"))
dp = Dispatcher()

PENDING_SCANS: dict[int, dict] = {}

CATEGORY_LABELS = {
    "protein": "🥩 Белок (мясо/рыба/яйца)",
    "dairy": "🥛 Молочка",
    "carbs": "🌾 Крупы и хлеб",
    "veggies_fruits": "🥦 Овощи и фрукты",
    "fats_sauces": "🥑 Масла и соусы",
    "snacks": "🍪 Снеки и сладкое",
    "other": "📦 Прочее",
}


@dp.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "Привет! Я **MacroFridge** — твой виртуальный холодильник и трекер расходов.\n\n"
        "📸 **Просто отправь фото:**\n"
        "• **Полок холодильника** — оценю остатки и КБЖВ\n"
        "• **Чека из магазина** (Biedronka, Lidl и др.) — расшифрую товары, солью вес с остатками и запишу траты\n\n"
        "Команды:\n"
        "/fridge — что сейчас есть в холодильнике\n"
        "/stats — расходы на еду за последние 7 дней",
        parse_mode="Markdown",
    )


@dp.message(Command("fridge"))
async def cmd_fridge(message: Message):
    items = await get_fridge_items(message.from_user.id)
    if not items:
        await message.answer("Холодильник пока пуст. Скинь фото продуктов или чека!")
        return

    lines = ["🧊 **Твой виртуальный холодильник:**\n"]
    for item in items:
        lines.append(
            f"• **{item['canonical_name']}** — {item['quantity']:.0f} {item['unit']} "
            f"(Б: {item['protein_100g']:.1f}г)"
        )
    await message.answer("\n".join(lines), parse_mode="Markdown")


@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    stats = await get_weekly_stats(message.from_user.id)
    if not stats:
        await message.answer("За последние 7 дней чеков ещё не было. Отправь фото чека из магазина!")
        return

    total = sum(row["spent"] for row in stats)
    lines = ["💸 **Расходы за последние 7 дней:**\n"]
    for row in stats:
        label = CATEGORY_LABELS.get(row["category"], row["category"])
        lines.append(f"• {label}: **{row['spent']:.2f} zł**")
    lines.append(f"\n**Итого:** {total:.2f} zł")
    await message.answer("\n".join(lines), parse_mode="Markdown")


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
        existing_names = [item["canonical_name"] for item in existing_items]

        scan_data = await analyze_photo(raw_bytes, existing_names)
        items = scan_data.get("items", [])

        if not items:
            await wait_msg.edit_text(
                "Не удалось распознать продукты или позиции чека. Попробуй снять чётче при хорошем свете."
            )
            return

        PENDING_SCANS[message.from_user.id] = scan_data
        is_receipt = scan_data["image_type"] == "receipt"

        if is_receipt:
            store = scan_data.get("store_name") or "Магазин"
            total_str = (
                f" ({scan_data['total_amount']:.2f} zł)"
                if scan_data.get("total_amount")
                else ""
            )
            lines = [f"🧾 **Чек: {store}{total_str}**\n"]
        else:
            lines = ["🧊 **Нашел на фото:**\n"]

        non_food_count = 0
        for item in items:
            if not item.get("is_food", True):
                non_food_count += 1
                continue

            name_key = item["canonical_name"].strip().lower()
            price_tag = f" — **{item['price']:.2f} zł**" if item.get("price") else ""

            if name_key in existing_map:
                old_qty = existing_map[name_key]["quantity"]
                new_qty = old_qty + item["quantity"]
                lines.append(
                    f"• **{item['canonical_name']}**: +{item['quantity']:.0f} {item['unit']} "
                    f"_(было {old_qty:.0f} → станет {new_qty:.0f} {item['unit']})_"
                    f"{price_tag}"
                )
            else:
                lines.append(
                    f"• **{item['canonical_name']}** — {item['quantity']:.0f} {item['unit']} "
                    f"(Б: {item['protein_100g']:.1f}г){price_tag}"
                )

        if non_food_count:
            lines.append(
                f"\n_Несъедобных позиций (пакеты/бытовое): {non_food_count} — учту в расходах, но не добавлю в холодильник._"
            )

        btn_text = (
            "✅ Сохранить покупки и расходы"
            if is_receipt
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
        await wait_msg.edit_text("\n".join(lines), reply_markup=kb, parse_mode="Markdown")

    except Exception as e:
        logging.exception("Ошибка при обработке фото")
        await wait_msg.edit_text(f"Произошла ошибка при обработке фото: {e}")


@dp.callback_query(F.data == "confirm_scan")
async def confirm_scan_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    scan_data = PENDING_SCANS.pop(user_id, None)

    if not scan_data:
        await callback.answer("Данные устарели, отправь фото заново.", show_alert=True)
        return

    items = scan_data.get("items", [])
    food_items = [i for i in items if i.get("is_food", True)]

    await upsert_fridge_items(user_id, food_items)

    if scan_data["image_type"] == "receipt":
        await save_receipt_transactions(
            user_id=user_id,
            store_name=scan_data.get("store_name"),
            items=items,
            fallback_total=scan_data.get("total_amount"),
        )
        await callback.message.edit_text(
            f"🧾 Обновил **{len(food_items)}** продуктов в холодильнике и записал чек в расходы!\n"
            "Проверить остатки: /fridge | Расходы: /stats",
            parse_mode="Markdown",
        )
    else:
        await callback.message.edit_text(
            f"🧊 Добавил **{len(food_items)}** позиций в холодильник!\n"
            "Посмотреть все запасы: /fridge",
            parse_mode="Markdown",
        )
    await callback.answer()


@dp.callback_query(F.data == "cancel_scan")
async def cancel_scan_callback(callback: CallbackQuery):
    PENDING_SCANS.pop(callback.from_user.id, None)
    await callback.message.edit_text("Отменено.")
    await callback.answer()


async def main():
    await init_db()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())