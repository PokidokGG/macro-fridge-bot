import html
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from app.domain.models import DailyProgress, PromosResponse, ScanPreview, StoreInfo


def format_progress(progress: DailyProgress) -> str:
    p_pct = min(100, int((progress.protein / max(1, progress.protein_goal)) * 100))
    return (
        "📊 <b>Прогресс за сегодня:</b>\n"
        f"• Белок: <b>{progress.protein:.1f} / {progress.protein_goal:.0f} г</b> ({p_pct}%)\n"
        f"• Калории: <b>{progress.kcal:.0f} / {progress.kcal_goal:.0f} ккал</b> "
        f"(Ж: {progress.fat:.0f}г | У: {progress.carbs:.0f}г)"
    )


def build_webapp_keyboard(webapp_url: str) -> InlineKeyboardMarkup | None:
    if not webapp_url.startswith("https://"):
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Открыть MacroFridge", web_app=WebAppInfo(url=webapp_url))]
        ]
    )


def build_promos_keyboard(stores: list[StoreInfo], active_store: str) -> InlineKeyboardMarkup:
    store_buttons = [
        InlineKeyboardButton(
            text=f"{'✓ ' if s.key == active_store else ''}{s.emoji} {s.name}",
            callback_data=f"promo_store:{s.key}",
        )
        for s in stores
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            store_buttons,
            [
                InlineKeyboardButton(
                    text="🔄 Проверить новую газетку",
                    callback_data=f"promo_refresh:{active_store}",
                )
            ],
        ]
    )


def format_scan_preview(preview: ScanPreview) -> tuple[str, str]:
    if preview.image_type == "meal":
        title = html.escape(preview.meal_name or "Приготовленное блюдо")
        lines = [f"🍽 <b>Блюдо: {title}</b>\n<i>Спишу из холодильника:</i>\n"]
        for entry in preview.items:
            name = html.escape(entry.item.canonical_name)
            unit = html.escape(entry.item.unit)
            if entry.in_fridge and not entry.unit_mismatch:
                lines.append(
                    f"• <b>{name}</b>: -{entry.item.quantity:.0f} {unit} "
                    f"<i>(останется {entry.projected_qty:.0f} {unit})</i>"
                )
            else:
                note = "другие ед. изм., учту КБЖВ" if entry.unit_mismatch else "в холодильнике не числится, учту КБЖВ"
                lines.append(f"• <b>{name}</b>: ~{entry.item.quantity:.0f} {unit} <i>({note})</i>")
        lines.append(
            f"\n🔥 Итого за приём: <b>{preview.total_macros.protein:.1f} г белка</b> | "
            f"<b>{preview.total_macros.kcal:.0f} ккал</b>"
        )
        return "\n".join(lines), "✅ Подтвердить списание"

    if preview.image_type == "receipt":
        store = html.escape(preview.store_name or "Магазин")
        total_str = f" ({preview.total_amount:.2f} zł)" if preview.total_amount else ""
        lines = [f"🧾 <b>Чек: {store}{total_str}</b>\n"]
        btn_text = "✅ Сохранить покупки и расходы"
    else:
        lines = ["🧊 <b>Нашел на фото:</b>\n"]
        btn_text = "➕ Добавить в холодильник"

    non_food = 0
    for entry in preview.items:
        if not entry.item.is_food:
            non_food += 1
            continue
        name = html.escape(entry.item.canonical_name)
        unit = html.escape(entry.item.unit)
        price_tag = f" — <b>{entry.item.price:.2f} zł</b>" if entry.item.price else ""
        if entry.in_fridge and not entry.unit_mismatch:
            lines.append(
                f"• <b>{name}</b>: +{entry.item.quantity:.0f} {unit} "
                f"<i>(было {entry.existing_qty:.0f} → станет {entry.projected_qty:.0f} {unit})</i>"
                f"{price_tag}"
            )
        else:
            lines.append(
                f"• <b>{name}</b> — {entry.item.quantity:.0f} {unit} "
                f"(Б: {entry.item.protein_100g:.1f}г){price_tag}"
            )
    if non_food:
        lines.append(
            f"\n<i>Несъедобных позиций: {non_food} — учту в расходах, не добавлю в холодильник.</i>"
        )
    return "\n".join(lines), btn_text


def format_promos_message(resp: PromosResponse) -> str:
    store = next((s for s in resp.stores if s.key == resp.active_store), None)
    emoji = store.emoji if store else "🛒"
    if not resp.promos:
        return (
            f"Не удалось разобрать свежую газетку <b>{html.escape(resp.store_name)}</b> на Blix. "
            "Загляни в консоль терминала или попробуй позже."
        )

    lines = [f"{emoji} <b>Акции {html.escape(resp.store_name)} (фокус на белок):</b>\n"]
    current_len = len(lines[0])
    for ep in resp.promos:
        p = ep.promo
        name = html.escape(p.product_name)
        promo_type = html.escape(p.promo_type or "Акция")
        unit = html.escape(p.price_unit or "")
        cond = html.escape(p.promo_condition or "")
        until = html.escape(p.valid_until or "")

        price_parts = [f"💥 <b>{promo_type}</b>"]
        if p.promo_price is not None:
            block = f"<b>{p.promo_price:.2f} zł</b>"
            if ep.discount_pct and p.regular_price is not None:
                block += f" <s>{p.regular_price:.2f} zł</s> (-{ep.discount_pct}%)"
            if unit:
                block += f" <i>({unit})</i>"
            price_parts.append(block)
        elif unit:
            price_parts.append(f"<i>({unit})</i>")

        badge_str = ""
        if ep.fridge_badge == "low":
            badge_str = " ⚠️ <i>(заканчивается!)</i>"
        elif ep.fridge_badge == "missing":
            badge_str = " 💡 <i>(нет дома)</i>"

        details = [d for d in (cond, until) if d]
        if p.protein_100g >= 5:
            details.append(f"Б: ~{p.protein_100g:.0f}г/100г")

        entry = f"• <b>{name}</b>{badge_str}\n  {' • '.join(price_parts)}\n  📅 <i>{' | '.join(details)}</i>"
        if current_len + len(entry) + 120 > 3950:
            break
        lines.append(entry)
        current_len += len(entry) + 1

    if resp.leaflet_id:
        lines.append(f"\n📰 <i>Источник: blix.pl (газетка #{html.escape(str(resp.leaflet_id))})</i>")
    return "\n".join(lines)