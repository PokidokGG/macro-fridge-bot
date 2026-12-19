import html
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.container import AppContainer
from app.domain.models import Recipe, ScanResult
from app.domain.rules import CATEGORY_META
from app.interfaces.bot.presenters import (
    build_promos_keyboard,
    build_webapp_keyboard,
    format_progress,
    format_promos_message,
    format_scan_preview,
)

logger = logging.getLogger(__name__)


def build_router(ctx: AppContainer) -> Router:
    router = Router()
    ttl = ctx.settings.pending_ttl_seconds

    @router.message(Command("start"))
    async def cmd_start(message: Message):
        kb = build_webapp_keyboard(ctx.settings.webapp_url)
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

    @router.message(Command("fridge"))
    async def cmd_fridge(message: Message):
        items = await ctx.fridge_service.get_fridge(message.from_user.id)
        if not items:
            await message.answer("Холодильник пока пуст. Скинь фото продуктов или чека!")
            return
        lines = ["🧊 <b>Твой виртуальный холодильник:</b>\n"]
        for item in items:
            name = html.escape(item.canonical_name)
            lines.append(
                f"• <b>{name}</b> — {item.quantity:.0f} {item.unit} (Б: {item.protein_100g:.1f}г)"
            )
        await message.answer("\n".join(lines), parse_mode="HTML")

    @router.message(Command("today"))
    async def cmd_today(message: Message):
        progress = await ctx.fridge_service.get_today_progress(message.from_user.id)
        await message.answer(format_progress(progress), parse_mode="HTML")

    @router.message(Command("goal"))
    async def cmd_goal(message: Message):
        parts = (message.text or "").split()
        if len(parts) != 3:
            await message.answer(
                "Укажи норму белка (г) и калорий через пробел.\nПример: <code>/goal 160 2500</code>",
                parse_mode="HTML",
            )
            return
        try:
            protein, kcal = float(parts[1]), float(parts[2])
            if protein <= 0 or kcal <= 0:
                raise ValueError
            await ctx.fridge_service.set_goals(message.from_user.id, protein, kcal)
            await message.answer(
                f"🎯 Новая дневная цель сохранена: <b>{protein:.0f} г белка</b> и <b>{kcal:.0f} ккал</b>.",
                parse_mode="HTML",
            )
        except ValueError:
            await message.answer(
                "Нужно ввести два положительных числа, например: <code>/goal 160 2500</code>",
                parse_mode="HTML",
            )

    @router.message(Command("stats"))
    async def cmd_stats(message: Message):
        total, _, rows = await ctx.fridge_service.get_weekly_stats(message.from_user.id)
        if not rows:
            await message.answer("За последние 7 дней чеков ещё не было. Отправь фото чека!")
            return
        lines = ["💸 <b>Расходы за последние 7 дней:</b>\n"]
        for row in rows:
            label = CATEGORY_META.get(row.category, {"full_label": row.category})["full_label"]
            lines.append(f"• {label}: <b>{row.spent:.2f} zł</b>")
        lines.append(f"\n<b>Итого:</b> {total:.2f} zł")
        await message.answer("\n".join(lines), parse_mode="HTML")

    async def send_promos(
        message: Message, user_id: int, store_key: str, refresh: bool, edit: bool
    ):
        store = ctx.promo_service.get_store(store_key)
        if not store:
            return
        kb = build_promos_keyboard(ctx.promo_service.list_stores(), store_key)
        loading = f"{store.emoji} Проверяю свежие газетки {store.name}..."
        target = await (message.edit_text(loading) if edit else message.answer(loading))
        try:
            resp = await ctx.promo_service.get_promos(user_id, store_key, refresh=refresh)
            await target.edit_text(format_promos_message(resp), reply_markup=kb, parse_mode="HTML")
        except Exception:
            logger.exception("Ошибка при загрузке акций %s", store.name)
            await target.edit_text(f"Не удалось загрузить акции {store.name}. Попробуй позже.")

    @router.message(Command("promos"))
    async def cmd_promos(message: Message):
        await send_promos(message, message.from_user.id, "biedronka", refresh=False, edit=False)

    @router.callback_query(F.data.startswith("promo_store:"))
    async def switch_store_cb(callback: CallbackQuery):
        store_key = callback.data.split(":", 1)[1]
        if not ctx.promo_service.get_store(store_key):
            await callback.answer("Магазин не найден")
            return
        await callback.answer()
        await send_promos(callback.message, callback.from_user.id, store_key, refresh=False, edit=True)

    @router.callback_query(F.data.startswith("promo_refresh:"))
    async def refresh_store_cb(callback: CallbackQuery):
        store_key = callback.data.split(":", 1)[1]
        if not ctx.promo_service.get_store(store_key):
            await callback.answer("Магазин не найден")
            return
        await callback.answer("Обновляю скидки...")
        await send_promos(callback.message, callback.from_user.id, store_key, refresh=True, edit=True)

    @router.message(Command("recipe"))
    async def cmd_recipe(message: Message):
        user_id = message.from_user.id
        fridge = await ctx.fridge_service.get_fridge(user_id)
        if not fridge:
            await message.answer("В холодильнике пусто — сначала сфоткай продукты или чек!")
            return
        wish = (message.text or "").replace("/recipe", "", 1).strip()
        wait_msg = await message.answer("👨‍🍳 Подбираю рецепты из твоих остатков...")
        try:
            recipes = await ctx.recipe_service.suggest(user_id, wish)
            if not recipes:
                await wait_msg.edit_text("Не удалось составить рецепт из текущих продуктов.")
                return
            await ctx.pending_repo.save(
                user_id, "recipes", [r.to_dict() for r in recipes], ttl_seconds=ttl
            )
            lines = ["👨‍🍳 <b>Вот что можно приготовить прямо сейчас:</b>\n"]
            buttons = []
            for idx, rec in enumerate(recipes):
                ing_str = ", ".join(
                    f"{html.escape(i.canonical_name)} ({i.quantity:.0f} {i.unit})"
                    for i in rec.ingredients
                )
                lines.append(
                    f"<b>{idx + 1}. {html.escape(rec.title)}</b> (~{rec.cook_time_min} мин | "
                    f"<b>{rec.totals.protein:.0f}г белка</b>, {rec.totals.kcal:.0f} ккал)\n"
                    f"<i>Ингредиенты:</i> {ing_str}\n"
                    f"<i>Как готовить:</i> {html.escape(rec.instructions)}\n"
                )
                buttons.append(
                    [InlineKeyboardButton(text=f"🍳 Приготовил и съел №{idx + 1}", callback_data=f"cook_recipe:{idx}")]
                )
            await wait_msg.edit_text(
                "\n".join(lines),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
                parse_mode="HTML",
            )
        except Exception:
            logger.exception("Ошибка генерации рецепта")
            await wait_msg.edit_text("Не удалось сгенерировать рецепт. Попробуй позже.")

    @router.callback_query(F.data.startswith("cook_recipe:"))
    async def cook_recipe_cb(callback: CallbackQuery):
        user_id = callback.from_user.id
        idx = int(callback.data.split(":")[1])
        saved = await ctx.pending_repo.pop(user_id, "recipes")
        if not saved or not isinstance(saved, list) or idx >= len(saved):
            await callback.answer("Рецепт устарел, вызови /recipe заново.", show_alert=True)
            return
        chosen = Recipe.from_dict(saved[idx])
        macros, progress = await ctx.recipe_service.cook(
            user_id, chosen.title, chosen.ingredients
        )
        await callback.message.edit_text(
            f"✅ Списал ингредиенты для <b>«{html.escape(chosen.title)}»</b>!\n"
            f"Записано: <b>+{macros.protein:.1f} г белка</b> ({macros.kcal:.0f} ккал)\n\n"
            f"{format_progress(progress)}",
            parse_mode="HTML",
        )
        await callback.answer()

    @router.message(F.photo | F.document)
    async def handle_image(message: Message, bot: Bot):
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
            scan, preview = await ctx.scan_service.preview_photo(
                message.from_user.id, file_io.read(), message.caption
            )
            if not scan.items:
                await wait_msg.edit_text("Не удалось распознать продукты или блюдо на фото.")
                return
            await ctx.pending_repo.save(
                message.from_user.id, "scan", scan.to_dict(), ttl_seconds=ttl
            )
            text, btn_text = format_scan_preview(preview)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text=btn_text, callback_data="confirm_scan"),
                        InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_scan"),
                    ]
                ]
            )
            await wait_msg.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            logger.exception("Ошибка обработки фото")
            await wait_msg.edit_text("Произошла ошибка при обработке фото. Попробуй ещё раз.")

    @router.message(F.text)
    async def handle_text_meal(message: Message):
        text_input = (message.text or "").strip()
        if not text_input or text_input.startswith("/"):
            return
        wait_msg = await message.answer("🧮 Считаю КБЖВ и сверяю с холодильником...")
        try:
            scan, preview = await ctx.scan_service.preview_text_meal(
                message.from_user.id, text_input
            )
            if not scan.items:
                await wait_msg.edit_text(
                    "Не понял, какие продукты списать. Пример: <i>«съел 3 яйца и 150г куриного филе»</i>.",
                    parse_mode="HTML",
                )
                return
            await ctx.pending_repo.save(
                message.from_user.id, "scan", scan.to_dict(), ttl_seconds=ttl
            )
            text, btn_text = format_scan_preview(preview)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text=btn_text, callback_data="confirm_scan"),
                        InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_scan"),
                    ]
                ]
            )
            await wait_msg.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            logger.exception("Ошибка разбора текста")
            await wait_msg.edit_text("Не удалось разобрать сообщение. Попробуй ещё раз.")

    @router.callback_query(F.data == "confirm_scan")
    async def confirm_scan_cb(callback: CallbackQuery):
        user_id = callback.from_user.id
        saved = await ctx.pending_repo.pop(user_id, "scan")
        if not saved or not isinstance(saved, dict):
            await callback.answer("Данные устарели, повтори действие.", show_alert=True)
            return
        outcome = await ctx.scan_service.confirm(user_id, ScanResult.from_dict(saved))
        if outcome.status == "meal_logged" and outcome.macros and outcome.progress:
            await callback.message.edit_text(
                f"✅ Списал продукты из холодильника!\n"
                f"Записано: <b>+{outcome.macros.protein:.1f} г белка</b> ({outcome.macros.kcal:.0f} ккал)\n\n"
                f"{format_progress(outcome.progress)}",
                parse_mode="HTML",
            )
        elif outcome.status == "receipt_saved":
            await callback.message.edit_text(
                f"🧾 Обновил <b>{outcome.added_count}</b> продуктов в холодильнике и записал чек в расходы!\n"
                "Проверить остатки: /fridge | Расходы: /stats",
                parse_mode="HTML",
            )
        else:
            await callback.message.edit_text(
                f"🧊 Добавил <b>{outcome.added_count}</b> позиций в холодильник!\n"
                "Посмотреть все запасы: /fridge",
                parse_mode="HTML",
            )
        await callback.answer()

    @router.callback_query(F.data == "cancel_scan")
    async def cancel_scan_cb(callback: CallbackQuery):
        await ctx.pending_repo.delete(callback.from_user.id, "scan")
        await callback.message.edit_text("Отменено.")
        await callback.answer()

    return router