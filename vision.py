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

# Основная быстрая модель + резервная на случай пиковой нагрузки (503)
MODELS_FALLBACK_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
]


class DetectedProduct(BaseModel):
    canonical_name: str = Field(
        description="Нормализованное название продукта на русском, например: Куриное филе, Яйца куриные, Творог"
    )
    category: Literal["protein", "dairy", "carbs", "veggies_fruits", "fats_sauces", "snacks", "other"]
    quantity: float = Field(description="Примерный вес в граммах или количество в штуках")
    unit: Literal["g", "pcs", "ml"]
    kcal_100g: float = Field(description="Калорийность на 100г или 1 шт (если unit=pcs)")
    protein_100g: float = Field(description="Белки на 100г или 1 шт")
    fat_100g: float = Field(description="Жиры на 100г или 1 шт")
    carbs_100g: float = Field(description="Углеводы на 100г или 1 шт")


class FridgeScanResult(BaseModel):
    items: list[DetectedProduct]


def normalize_image_to_jpeg(image_bytes: bytes) -> bytes:
    """Конвертирует любое фото (включая HEIC с iPhone) в сжатый JPEG."""
    img = Image.open(BytesIO(image_bytes))
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    img.thumbnail((1600, 1600))
    output = BytesIO()
    img.save(output, format="JPEG", quality=85)
    return output.getvalue()


async def analyze_fridge_photo(raw_bytes: bytes) -> list[dict]:
    jpeg_bytes = normalize_image_to_jpeg(raw_bytes)

    prompt = (
        "Ты — нутрициолог и помощник по учету продуктов. "
        "На фото показаны полки холодильника или продукты на столе. "
        "Определи все съедобные продукты, оцени их примерный остаток (в граммах 'g', миллилитрах 'ml' или штуках 'pcs' для яиц/фруктов) "
        "и укажи средние КБЖВ. Игнорируй кастрюли, контейнеры без понятного содержимого и несъедобные предметы."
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
                        response_schema=FridgeScanResult,
                        temperature=0.2,
                    ),
                )
                result = FridgeScanResult.model_validate_json(response.text)
                return [item.model_dump() for item in result.items]

            except (ServerError, ClientError) as e:
                last_error = e
                logging.warning(
                    f"Модель {model_name} недоступна (попытка {attempt}/2): {e}. Переключаюсь..."
                )
                await asyncio.sleep(1.5)

    raise last_error