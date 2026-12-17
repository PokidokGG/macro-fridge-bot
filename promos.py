import asyncio
import html
import logging
import re
from datetime import datetime
from io import BytesIO

import aiohttp
from PIL import Image
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from pydantic import BaseModel, Field
from google.genai import types
from google.genai.errors import ServerError, ClientError

from db import get_cached_promos
from vision import client

PROMO_MODELS_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-2.5-flash",
]

MAX_PAGES_PER_SCAN = 6
MAX_VISION_ATTEMPTS = 4
SKIPPED_LEAFLETS: set[str] = set()

# Единый реестр магазинов: чтобы добавить Kaufland, Aldi или Netto — допиши 4 строки сюда
STORES: dict[str, dict] = {
    "biedronka": {
        "name": "Biedronka",
        "emoji": "🐞",
        "blix_slug": "biedronka",
    },
    "lidl": {
        "name": "Lidl",
        "emoji": "🔵",
        "blix_slug": "lidl",
    },
}

NON_FOOD_KEYWORDS = (
    "pełnoletn", "alkohol", "wino", "piwo", "wódk", "whisk", "szampan",
    "zabawk", "odzież", "moda", "ubrani", "narzędzi", "warsztat", "ogród",
    "kosmetyk", "książk", "katalog prezent", "dekoracj", "choink", "meble",
    "rtv", "agd", "parkside", "biedronka home", "non-food", "przemysłow",
)

FOOD_KEYWORDS = (
    "lada", "mięs", "wędlin", "ryb", "nabiał", "ser", "owoc", "warzyw",
    "śwież", "od czwartku", "od poniedziałku", "od środy", "od piątku",
    "od soboty", "tygodnia", "spożyw", "taniej", "aktualna", "od dziś", "smak",
)

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
    "Referer": "https://blix.pl/",
}

FRIDGE_KEYWORDS_MAP = {
    "кури": "курин",
    "филе": "курин",
    "индей": "индей",
    "яйц": "яйц",
    "творог": "творог",
    "сыр": "сыр",
    "йогурт": "йогурт",
    "скир": "йогурт",
    "молок": "молок",
}


class StorePromo(BaseModel):
    product_name: str = Field(
        description=(
            "Название на естественном русском + оригинал в скобках. "
            "Переводи грамотно: 'kurczak' -> 'Курица/Куриное филе' (не 'курчак'), "
            "'luzem' -> 'на развес' (не 'лузэм')."
        )
    )
    promo_type: str = Field(
        description="Краткая механика скидки: '1+1 GRATIS', '2+1 GRATIS', '-45%', 'Суперцена', 'С картой'"
    )
    promo_price: float | None = Field(
        default=None,
        description="Цена СО СКИДКОЙ в злотых (zł), например 11.99. Если не указана — null.",
    )
    regular_price: float | None = Field(
        default=None,
        description="Обычная/перечёркнутая цена БЕЗ СКИДКИ в злотых (zamiast / cena regularna / najniższa z 30 dni). Если не видна — null.",
    )
    price_unit: str = Field(
        default="",
        description="Кратко за что цена: 'за 1 кг', 'за 500 г', 'за 1 шт (от 2 шт)', 'за 10 шт'. Без дубля в promo_condition.",
    )
    promo_condition: str = Field(
        default="",
        description="Краткое доп. условие НА РУССКОМ (например: 'купон в Lidl Plus', 'лимит 3 кг на карту'). НЕ дублируй количество из price_unit.",
    )
    valid_until: str = Field(
        description="Даты действия (например: '18.12 – 20.12' или 'до 21.12'), иначе 'на этой неделе'"
    )
    protein_100g: float = Field(
        description="Примерное содержание белка на 100г продукта (курица ~22, рыба ~18, творог ~18, сыр ~25, яйца ~13, скир ~11, овощи/фрукты/масло ~1)"
    )


class PromoScanResult(BaseModel):
    promos: list[StorePromo]


def _extract_leaflet_candidates(page_html: str, store_slug: str) -> list[str]:
    pattern = re.compile(
        rf'<a\b([^>]*href=["\'][^"\']*?/sklep/{re.escape(store_slug)}/gazetka/(\d+)/?[^"\']*["\'][^>]*)>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    texts_by_id: dict[str, list[str]] = {}
    order: list[str] = []

    for m in pattern.finditer(page_html):
        attrs, lid, inner = m.group(1), m.group(2), m.group(3)
        if lid not in texts_by_id:
            texts_by_id[lid] = []
            order.append(lid)

        snippets = re.findall(r'(?:title|alt|aria-label)=["\']([^"\']+)["\']', attrs + " " + inner, re.I)
        inner_text = re.sub(r"<[^>]+>", " ", inner)
        trailing = page_html[m.end() : m.end() + 200].split("<a", 1)[0]
        trailing_text = re.sub(r"<[^>]+>", " ", trailing)

        combined = html.unescape(
            re.sub(r"\s+", " ", " ".join(snippets) + " " + inner_text + " " + trailing_text)
        ).strip().lower()
        if combined:
            texts_by_id[lid].append(combined)

    scored: list[tuple[int, int, str]] = []
    for idx, lid in enumerate(order):
        blob = " ".join(texts_by_id[lid])
        score = -100 if any(bad in blob for bad in NON_FOOD_KEYWORDS) else 0
        score += sum(10 for good in FOOD_KEYWORDS if good in blob)
        scored.append((-score, idx, lid))

    scored.sort()
    return [lid for _, _, lid in scored]


def _extract_leaflet_title(leaflet_html: str) -> str:
    chunks = []
    for pat in (
        r"<title[^>]*>(.*?)</title>",
        r"<h1[^>]*>(.*?)</h1>",
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']',
    ):
        m = re.search(pat, leaflet_html, re.IGNORECASE | re.DOTALL)
        if m:
            chunks.append(re.sub(r"<[^>]+>", " ", m.group(1)))
    return html.unescape(re.sub(r"\s+", " ", " ".join(chunks))).strip()


def _extract_leaflet_page_urls(leaflet_html: str, leaflet_id: str) -> list[str]:
    pattern = re.compile(
        rf'https://imgproxy\.blix\.pl/image/leaflet/{re.escape(leaflet_id)}/[^"\'\s<>)]+',
        re.IGNORECASE,
    )
    best_by_base: dict[str, tuple[int, str]] = {}

    for raw_u in pattern.findall(leaflet_html):
        u = html.unescape(raw_u)
        if "thumb" in u.lower():
            continue
        base = u.split("?", 1)[0]
        m_bucket = re.search(r"bucket=(\d+)", u)
        bucket = int(m_bucket.group(1)) if m_bucket else 0
        if base not in best_by_base or bucket > best_by_base[base][0]:
            best_by_base[base] = (bucket, u)

    return [pair[1] for pair in best_by_base.values()]


def _to_jpeg_bytes(raw: bytes, max_width: int = 1100, max_height: int = 1600) -> bytes:
    img = Image.open(BytesIO(raw))
    if img.mode in ("RGBA", "P", "LA"):
        img = img.convert("RGB")
    img.thumbnail((max_width, max_height))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=84)
    return buf.getvalue()


async def _fetch_text(session: aiohttp.ClientSession, url: str) -> str:
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status == 200:
                return await resp.text(errors="ignore")
            logging.warning(f"Blix вернул HTTP {resp.status} для {url}")
    except Exception as e:
        logging.warning(f"Ошибка загрузки {url}: {e}")
    return ""


async def _fetch_image_jpeg(session: aiohttp.ClientSession, url: str) -> bytes | None:
    try:
        async with session.get(
            url,
            headers={**HTTP_HEADERS, "Accept": "image/webp,image/jpeg,image/*,*/*;q=0.8"},
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                logging.warning(f"imgproxy вернул HTTP {resp.status} для {url}")
                return None
            raw = await resp.read()
            if len(raw) < 5000:
                return None
            return await asyncio.to_thread(_to_jpeg_bytes, raw)
    except Exception as e:
        logging.warning(f"Ошибка загрузки картинки газетки {url}: {e}")
        return None


async def _call_gemini_vision_json(image_jpegs: list[bytes], prompt: str) -> PromoScanResult:
    parts = [types.Part.from_bytes(data=b, mime_type="image/jpeg") for b in image_jpegs]
    parts.append(prompt)

    last_error = None
    for model_name in PROMO_MODELS_CHAIN:
        try:
            response = await client.aio.models.generate_content(
                model=model_name,
                contents=parts,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=PromoScanResult,
                    temperature=0.1,
                ),
            )
            return PromoScanResult.model_validate_json(response.text)
        except (ServerError, ClientError) as e:
            last_error = e
            logging.warning(f"Модель {model_name} недоступна для разбора газетки: {e}")
            await asyncio.sleep(1.5)

    raise last_error


async def fetch_store_promos(store_key: str) -> list[dict]:
    """Ищет актуальную продуктовую газетку с Blix и перебирает кандидатов, если попалась несъедобная."""
    store = STORES[store_key]
    slug = store["blix_slug"]
    store_url = f"https://blix.pl/sklep/{slug}/"

    cached_any = await get_cached_promos(store["name"], max_age_hours=24 * 30)
    cached_lid = cached_any[0].get("leaflet_id") if cached_any else None
    today_str = datetime.now().strftime("%d.%m.%Y")

    vision_attempts = 0
    fallback_results: list[dict] = []

    async with aiohttp.ClientSession(headers=HTTP_HEADERS) as session:
        shop_html = await _fetch_text(session, store_url)
        if not shop_html:
            return []

        candidates = _extract_leaflet_candidates(shop_html, slug)
        logging.info(f"[{store['name']}] Найдено газеток: {len(candidates)}, топ-5: {candidates[:5]}")
        if not candidates:
            return []

        for lid in candidates[:10]:
            if lid in SKIPPED_LEAFLETS:
                continue

            if cached_lid and lid == cached_lid:
                logging.info(f"[{store['name']}] Газетка #{lid} уже в кэше — отдаю без вызова Gemini.")
                return cached_any

            leaflet_url = f"https://blix.pl/sklep/{slug}/gazetka/{lid}/?pageNumber=1"
            leaflet_html = await _fetch_text(session, leaflet_url)
            if not leaflet_html:
                continue

            title_text = _extract_leaflet_title(leaflet_html)
            if any(bad in title_text.lower() for bad in NON_FOOD_KEYWORDS):
                logging.info(f"[{store['name']}] Пропускаю несъедобную #{lid}: «{title_text[:70]}».")
                SKIPPED_LEAFLETS.add(lid)
                continue

            urls = _extract_leaflet_page_urls(leaflet_html, lid)
            if len(urls) < 2:
                continue

            if vision_attempts >= MAX_VISION_ATTEMPTS:
                break

            page_urls = urls[:MAX_PAGES_PER_SCAN]
            logging.info(f"[{store['name']}] Скачиваю {len(page_urls)} стр. газетки #{lid}...")
            downloaded = await asyncio.gather(*[_fetch_image_jpeg(session, u) for u in page_urls])
            image_jpegs = [b for b in downloaded if b]
            if not image_jpegs:
                continue

            prompt = (
                f"Сегодня {today_str}. Перед тобой первые {len(image_jpegs)} страниц актуальной газетки "
                f"польского магазина {store['name']} с сайта Blix.\n"
                "Выпиши от 10 до 14 САМЫХ ВЫГОДНЫХ акций на продукты питания "
                "(приоритет: курица, индейка, мясо, рыба, яйца, творог, сыр, скир/йогурты, молоко, затем овощи, фрукты, крупы).\n\n"
                "ПРАВИЛА:\n"
                "1. Бери ТОЛЬКО то, что реально видно на картинках. Не выдумывай цены.\n"
                "2. Игнорируй бытовую химию, корм, посуду, одежду и алкоголь. Если еды нет — верни пустой список.\n"
                "3. Пиши названия и условия на естественном русском (никаких 'курчак', 'лузэм' и длинных польских фраз про активацию купона — пиши кратко 'с картой' / 'Lidl Plus').\n"
                "4. Не дублируй количество штук одновременно в price_unit и promo_condition.\n"
                "5. Отсортируй список так, чтобы высокобелковые продукты шли первыми."
            )

            vision_attempts += 1
            parsed = await _call_gemini_vision_json(image_jpegs, prompt)

            results = []
            for item in parsed.promos:
                if item.promo_price is None and not any(
                    m in item.promo_type.lower()
                    for m in ("1+1", "2+1", "3+1", "gratis", "%", "taniej", "zł", "zl")
                ):
                    continue
                d = item.model_dump()
                d["leaflet_id"] = lid
                results.append(d)

            if len(results) >= 2:
                return results[:14]

            if results and not fallback_results:
                fallback_results = results
            elif not parsed.promos:
                SKIPPED_LEAFLETS.add(lid)

    return fallback_results


def enrich_promos_with_fridge(promos: list[dict], fridge_items: list[dict]) -> list[dict]:
    """Добавляет к каждой акции вычисленный % скидки и метку относительно остатков дома."""
    fridge_names_lower = [i["canonical_name"].strip().lower() for i in fridge_items]
    low_stock_names = [
        i["canonical_name"].strip().lower()
        for i in fridge_items
        if (i["unit"] == "pcs" and i["quantity"] <= 4)
        or (i["unit"] in ("g", "ml") and i["quantity"] <= 250)
    ]

    enriched = []
    for p in promos:
        item = dict(p)
        p_new = item.get("promo_price")
        p_old = item.get("regular_price")
        if p_new is not None and p_old is not None and float(p_old) > float(p_new):
            item["discount_pct"] = round((1 - float(p_new) / float(p_old)) * 100)
        else:
            item["discount_pct"] = None

        badge = None
        prot = float(item.get("protein_100g") or 0)
        name_low = item["product_name"].lower()
        for kw, target in FRIDGE_KEYWORDS_MAP.items():
            if kw in name_low:
                if any(target in low for low in low_stock_names):
                    badge = "low"
                elif not any(target in f for f in fridge_names_lower) and prot >= 10:
                    badge = "missing"
                break
        item["fridge_badge"] = badge
        enriched.append(item)

    return enriched


def build_promos_keyboard(active_store: str) -> InlineKeyboardMarkup:
    store_buttons = [
        InlineKeyboardButton(
            text=f"{'✓ ' if key == active_store else ''}{cfg['emoji']} {cfg['name']}",
            callback_data=f"promo_store:{key}",
        )
        for key, cfg in STORES.items()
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


def format_promos_message(
    store_key: str, promos: list[dict], fridge_items: list[dict]
) -> str:
    store = STORES[store_key]
    if not promos:
        return (
            f"Не удалось разобрать свежую газетку <b>{store['name']}</b> на Blix. "
            "Загляни в консоль терминала или попробуй позже."
        )

    enriched = enrich_promos_with_fridge(promos, fridge_items)
    lines = [f"{store['emoji']} <b>Акции {store['name']} (фокус на белок):</b>\n"]
    current_len = len(lines[0])

    for p in enriched:
        name = html.escape(p["product_name"])
        promo_type = html.escape(p.get("promo_type") or "Акция")
        unit = html.escape(p.get("price_unit") or "")
        cond = html.escape(p.get("promo_condition") or "")
        until = html.escape(p.get("valid_until") or "")
        prot = float(p.get("protein_100g") or 0)

        p_new = p.get("promo_price")
        p_old = p.get("regular_price")
        disc = p.get("discount_pct")

        price_parts = [f"💥 <b>{promo_type}</b>"]
        if p_new is not None:
            price_block = f"<b>{float(p_new):.2f} zł</b>"
            if disc:
                price_block += f" <s>{float(p_old):.2f} zł</s> (-{disc}%)"
            if unit:
                price_block += f" <i>({unit})</i>"
            price_parts.append(price_block)
        elif unit:
            price_parts.append(f"<i>({unit})</i>")

        badge_str = ""
        if p["fridge_badge"] == "low":
            badge_str = " ⚠️ <i>(заканчивается!)</i>"
        elif p["fridge_badge"] == "missing":
            badge_str = " 💡 <i>(нет дома)</i>"

        details = []
        if cond:
            details.append(cond)
        if until:
            details.append(until)
        if prot >= 5:
            details.append(f"Б: ~{prot:.0f}г/100г")

        entry = (
            f"• <b>{name}</b>{badge_str}\n"
            f"  {' • '.join(price_parts)}\n"
            f"  📅 <i>{' | '.join(details)}</i>"
        )
        if current_len + len(entry) + 120 > 3950:
            break
        lines.append(entry)
        current_len += len(entry) + 1

    lid = enriched[0].get("leaflet_id")
    if lid:
        lines.append(f"\n📰 <i>Источник: blix.pl (газетка #{html.escape(str(lid))})</i>")

    return "\n".join(lines)