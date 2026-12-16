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
from db import init_db, upsert_fridge_items, get_fridge_items
from vision import analyze_fridge_photo

logging.basicConfig(level=logging.INFO)

bot = Bot(token=os.getenv("BOT_TOKEN"))
dp = Dispatcher()

# Временное хранилище распознанных списков до нажатия кнопки "Подтвердить"
PENDING_SCANS: dict[int, list[dict]] = {}


@dp.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "Привет! Я твой виртуальный холодильник и трекер белка.\n\n"
        "📸 **Что делать сейчас:**\n"
        "Открой холодильник на iPhone, сделай фото полок и отправь сюда.\n\n"
        "Команды:\n"
        "/fridge — посмотреть, что сейчас есть дома"
    )


@dp.message(Command("fridge"))
async def cmd_fridge(message: Message):
    items = await get_fridge_items(message.from_user.id)
    if not items:
        await message.answer("Холодильник пока пуст. Скинь фото продуктов!")
        return

    lines = ["🧊 **Твой виртуальный холодильник:**\n"]
    for item in items:
        lines.append(
            f"• **{item['canonical_name']}** — {item['quantity']:.0f} {item['unit']} "
            f"(Б: {item['protein_100g']:.1f}г)"
        )
    await message.answer("\n".join(lines), parse_mode="Markdown")


@dp.message(F.photo | F.document)
async def handle_fridge_image(message: Message):
    # Проверяем, что документ — это изображение (актуально для HEIC с iPhone)
    if message.document:
        filename = (message.document.file_name or "").lower()
        if not filename.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
            await message.answer("Пожалуйста, отправь изображение (JPG, PNG или HEIC).")
            return
        file_id = message.document.file_id
    else:
        file_id = message.photo[-1].file_id

    wait_msg = await message.answer("🔍 Анализирую продукты на фото...")

    try:
        tg_file = await bot.get_file(file_id)
        file_io = await bot.download_file(tg_file.file_path)
        raw_bytes = file_io.read()

        items = await analyze_fridge_photo(raw_bytes)
        if not items:
            await wait_msg.edit_text("Не удалось распознать продукты на фото. Попробуй снять ближе или при лучшем освещении.")
            return

        PENDING_SCANS[message.from_user.id] = items

        lines = ["✅ **Нашел на фото:**\n"]
        for item in items:
            lines.append(
                f"• {item['canonical_name']} — ~{item['quantity']:.0f} {item['unit']} "
                f"({item['kcal_100g']:.0f} ккал / Б {item['protein_100g']:.1f}г)"
            )

        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="➕ Добавить в холодильник",
                        callback_data="confirm_fridge",
                    ),
                    InlineKeyboardButton(
                        text="❌ Отмена",
                        callback_data="cancel_fridge",
                    ),
                ]
            ]
        )
        await wait_msg.edit_text("\n".join(lines), reply_markup=kb, parse_mode="Markdown")

    except Exception as e:
        logging.exception("Ошибка при распознавании фото")
        await wait_msg.edit_text(f"Произошла ошибка при обработке фото: {e}")


@dp.callback_query(F.data == "confirm_fridge")
async def confirm_fridge_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    items = PENDING_SCANS.pop(user_id, None)

    if not items:
        await callback.answer("Список устарел, отправь фото заново.", show_alert=True)
        return

    await upsert_fridge_items(user_id, items)
    await callback.message.edit_text(
        f"🧊 Сохранил **{len(items)}** позиций в твой виртуальный холодильник!\n"
        "Посмотреть все запасы: /fridge",
        parse_mode="Markdown",
    )
    await callback.answer()


@dp.callback_query(F.data == "cancel_fridge")
async def cancel_fridge_callback(callback: CallbackQuery):
    PENDING_SCANS.pop(callback.from_user.id, None)
    await callback.message.edit_text("Отменено. Можешь сделать другое фото.")
    await callback.answer()


async def main():
    await init_db()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())