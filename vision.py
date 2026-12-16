import asyncio
import logging
import os
from io import BytesIO
from typing import Literal

from PIL import Image
from pillow_heif import register_heif_opener
from pydantic import BaseModel, Field
from google import genai
from google.genai import types
from google.genai.errors import ServerError, ClientError

register_heif_opener()

client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

MODELS_FALLBACK_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
]


class DetectedProduct(BaseModel):
    canonical_name: str = Field(
        description="Нормализованное название продукта на русском (например: Куриное филе, Яйца куриные, Творог). "
                    "Если продукт совпадает по смыслу со списком уже имеющихся в холодильнике — используй ТОЧНО такое же название."
    )
    category: Literal["protein", "dairy", "carbs", "veggies_fruits", "fats_sauces", "snacks", "other"]
    is_food: bool = Field(
        default=True,
        description="True для еды и напитков. False для пакетов (torba), бытовой химии, кауции и прочего несъедобного."
    )
    quantity: float = Field(
        description="Вес в граммах ('g'), миллилитрах ('ml') или штуках ('pcs'). "
                    "Если продукт есть в холодильнике, используй ту же единицу измерения (unit)!"
    )
    unit: Literal["g", "pcs", "ml"]
    price: float | None = Field(
        default=None,
        description="Итоговая цена позиции по чеку с учётом скидки (Rabat), если это чек. Иначе null."
    )
    kcal_100g: float = Field(description="Калорийность на 100г / 100мл или 1 шт (если unit=pcs)")
    protein_100g: float = Field(description="Белки на 100г / 100мл или 1 шт")
    fat_100g: float = Field(description="Жиры на 100г / 100мл или 1 шт")
    carbs_100g: float = Field(description="Углеводы на 100г / 100мл или 1 шт")


class PhotoAnalysisResult(BaseModel):
    image_type: Literal["fridge", "receipt", "meal"] = Field(
        description="'receipt' — магазинный чек; "
                    "'fridge' — полки холодильника, упаковки или купленные продукты для ДОБАВЛЕНИЯ в запасы; "
                    "'meal' — готовое блюдо на тарелке/в миске или еда, которую пользователь приготовил/ест (для СПИСАНИЯ из холодильника)."
    )
    meal_name: str | None = Field(
        default=None,
        description="Название готового блюда (например: Жареная курица с картофелем и яйцом), если image_type='meal'."
    )
    store_name: str | None = Field(
        default=None,
        description="Название магазина (например, Biedronka, Lidl), если image_type='receipt'."
    )
    total_amount: float | None = Field(
        default=None,
        description="Общая сумма чека (SUMA PLN), если image_type='receipt'."
    )
    items: list[DetectedProduct]


def normalize_image_to_jpeg(image_bytes: bytes) -> bytes:
    """Конвертирует фото (включая HEIC с iPhone) в сжатый JPEG."""
    img = Image.open(BytesIO(image_bytes))
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    img.thumbnail((2000, 2000))
    output = BytesIO()
    img.save(output, format="JPEG", quality=88)
    return output.getvalue()


async def analyze_photo(
    raw_bytes: bytes,
    existing_items: list[dict],
    caption: str | None = None,
) -> dict:
    jpeg_bytes = normalize_image_to_jpeg(raw_bytes)

    if existing_items:
        existing_str = ", ".join(
            f"{i['canonical_name']} ({i['quantity']:.0f} {i['unit']})"
            for i in existing_items
        )
    else:
        existing_str = "холодильник пока пуст"

    caption_note = f"\nКомментарий пользователя к фото: «{caption}»." if caption else ""

    prompt = (
        "Ты — умный нутрициолог и ассистент по учёту продуктов и расходов (особенно в Польше: Biedronka, Lidl, Żabka).\n"
        f"Сейчас в холодильнике пользователя есть: [{existing_str}].{caption_note}\n\n"
        "Определи тип фото ('receipt', 'fridge' или 'meal') и разбери содержимое:\n"
        "1. ЕСЛИ ЭТО ЧЕК ('receipt'): Расшифруй польские сокращения (JAJA = Яйца куриные в 'pcs', PIERŚ Z KURCZ. = Куриное филе в 'g', "
        "SER TWAROG. = Творог в 'g'), вычти строки скидок ('Rabat'/'Opust') из цены товара, отметь пакеты ('TORBA') как is_food=False. "
        "Совпадающие товары называй ТОЧНО как в списке холодильника.\n"
        "2. ЕСЛИ ЭТО ГОТОВОЕ БЛЮДО / ЕДА НА ТАРЕЛКЕ ('meal'): Пользователь приготовил это сам и хочет СПИСАТЬ потраченные продукты из холодильника. "
        "Укажи название блюда в meal_name, а в items перечисли исходные сырые ингредиенты, из которых оно состоит, и их примерный вес/количество. "
        "Максимально сопоставляй ингредиенты с тем, что есть в холодильнике (используй ТОЧНО те же canonical_name и unit).\n"
        "3. ЕСЛИ ЭТО ПОЛКИ ХОЛОДИЛЬНИКА ИЛИ УПАКОВКИ ПРОДУКТОВ ('fridge'): Оцени остатки для добавления в базу.\n"
        "4. КБЖВ всегда указывай на 100г / 100мл (если unit='g' или 'ml') или на 1 штуку (если unit='pcs')."
    )

    last_error = None

    for model_name in MODELS_FALLBACK_CHAIN:
        for attempt in range(1, 3):
            try:
                response = await client.aio.models.generate_content(
                    model=model_name,
                    contents=[
                        types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                        prompt,
                    ],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=PhotoAnalysisResult,
                        temperature=0.15,
                    ),
                )
                result = PhotoAnalysisResult.model_validate_json(response.text)
                return result.model_dump()

            except (ServerError, ClientError) as e:
                last_error = e
                logging.warning(
                    f"Модель {model_name} недоступна (попытка {attempt}/2): {e}. Переключаюсь..."
                )
                await asyncio.sleep(1.5)

    raise last_error