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
        description="Нормализованное название на русском (например: Куриное филе, Яйца куриные, Творог). "
                    "Если продукт совпадает по смыслу со списком уже имеющихся в холодильнике — используй ТОЧНО такое же название."
    )
    category: Literal["protein", "dairy", "carbs", "veggies_fruits", "fats_sauces", "snacks", "other"]
    is_food: bool = Field(
        default=True,
        description="True для еды и напитков. False для пакетов (torba), бытовой химии, кауции и прочего несъедобного."
    )
    quantity: float = Field(description="Вес в граммах ('g'), миллилитрах ('ml') или штуках ('pcs')")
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
    image_type: Literal["fridge", "receipt"] = Field(
        description="'receipt', если на фото магазинный чек/фактура; 'fridge', если на фото продукты или полки холодильника."
    )
    store_name: str | None = Field(
        default=None,
        description="Название магазина (например, Biedronka, Lidl, Żabka), если это чек."
    )
    total_amount: float | None = Field(
        default=None,
        description="Общая сумма чека (SUMA PLN), если это чек."
    )
    items: list[DetectedProduct]


def normalize_image_to_jpeg(image_bytes: bytes) -> bytes:
    """Конвертирует фото (включая HEIC с iPhone) в сжатый JPEG, сохраняя читаемость текста чека."""
    img = Image.open(BytesIO(image_bytes))
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    # 2000px по длинной стороне, чтобы мелкий шрифт длинных чеков Biedronka читался без мыла
    img.thumbnail((2000, 2000))
    output = BytesIO()
    img.save(output, format="JPEG", quality=88)
    return output.getvalue()


async def analyze_photo(raw_bytes: bytes, existing_names: list[str]) -> dict:
    jpeg_bytes = normalize_image_to_jpeg(raw_bytes)

    existing_str = ", ".join(existing_names) if existing_names else "холодильник пока пуст"

    prompt = (
        "Ты — умный ассистент по учёту продуктов, КБЖВ и расходов на еду (особенно в польских магазинах: Biedronka, Lidl, Żabka, Auchan).\n"
        f"Сейчас в холодильнике пользователя уже есть следующие продукты: [{existing_str}].\n\n"
        "Определи, что на фото: магазинный чек ('receipt') или продукты/полки ('fridge').\n"
        "Правила разбора:\n"
        "1. SMART MERGE: Если распознанный продукт по сути совпадает с одним из продуктов в списке холодильника "
        "(например, в холодильнике есть 'Куриное филе', а в чеке 'PIERŚ Z KURCZ. VAC'), запиши в canonical_name ТОЧНО 'Куриное филе', чтобы их вес просуммировался.\n"
        "2. ПОЛЬСКИЕ ЧЕКИ: Расшифровывай сокращения (JAJA = Яйца куриные в 'pcs', SER TWAROG. = Творог в 'g', MLEKO = Молоко в 'ml', BANANY LUZ 0,850 = Бананы 850 'g'). "
        "Если под товаром идёт строка скидки ('Rabat' / 'Opust'), вычти скидку из цены позиции, чтобы 'price' отражала реально уплаченную сумму.\n"
        "3. НЕСЪЕДОБНОЕ: Пакеты ('TORBA'), депозиты за бутылки ('KAUCJA') и бытовые товары отмечай как is_food=False и category='other'.\n"
        "4. Если на фото продукты/холодильник ('fridge'), оцени примерный остаток каждого съедобного продукта и укажи средние КБЖВ."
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
                        temperature=0.1,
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