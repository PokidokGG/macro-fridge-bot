import asyncio
import logging
from typing import TypeVar

from google.genai import types
from google.genai.errors import ClientError, ServerError
from pydantic import BaseModel, Field

from app.domain.models import FridgeItem, Promo, Recipe, ScanResult

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

PROMO_MODELS_CHAIN = (
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-2.5-flash",
)


class StorePromoSchema(BaseModel):
    product_name: str = Field(
        description=(
            "Название на естественном русском + оригинал в скобках. "
            "'kurczak' -> 'Курица/Куриное филе', 'luzem' -> 'на развес'."
        )
    )
    promo_type: str = Field(
        description="Механика скидки: '1+1 GRATIS', '2+1 GRATIS', '-45%', 'Суперцена', 'С картой'"
    )
    promo_price: float | None = Field(default=None)
    regular_price: float | None = Field(default=None)
    price_unit: str = Field(default="")
    promo_condition: str = Field(default="")
    valid_until: str = Field(default="на этой неделе")
    protein_100g: float = Field(default=0.0)


class PromoScanSchema(BaseModel):
    promos: list[StorePromoSchema]


async def call_gemini_with_fallback(
    client,
    contents: list,
    response_schema: type[T],
    models: tuple[str, ...] = PROMO_MODELS_CHAIN,
    temperature: float = 0.1,
) -> T:
    """Переиспользуемая цепочка fallback-моделей Gemini."""
    last_error: Exception | None = None
    for model_name in models:
        try:
            response = await client.aio.models.generate_content(
                model=model_name,
                contents=contents,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=response_schema,
                    temperature=temperature,
                ),
            )
            return response_schema.model_validate_json(response.text)
        except (ServerError, ClientError) as e:
            last_error = e
            logger.warning("Модель %s недоступна: %s", model_name, e)
            await asyncio.sleep(1.5)
    raise last_error or RuntimeError("Ни одна модель Gemini не ответила")


class GeminiLLMGateway:
    """Адаптер поверх существующих vision.py и chef.py (ленивый импорт для чистоты тестов)."""

    async def analyze_photo(
        self,
        raw_bytes: bytes,
        existing_items: list[FridgeItem],
        caption: str | None = None,
    ) -> ScanResult:
        from vision import analyze_photo as legacy_analyze_photo

        raw = await legacy_analyze_photo(
            raw_bytes, [i.to_dict() for i in existing_items], caption
        )
        return ScanResult.from_dict(raw)

    async def parse_eaten_text(
        self, text: str, existing_items: list[FridgeItem]
    ) -> ScanResult:
        from chef import parse_eaten_text as legacy_parse_eaten_text

        parsed = await legacy_parse_eaten_text(
            text, [i.to_dict() for i in existing_items]
        )
        return ScanResult.from_dict(
            {
                "image_type": "meal",
                "meal_name": parsed.get("meal_name") or "Перекус",
                "items": parsed.get("items", []),
            }
        )

    async def generate_recipes(
        self, items: list[FridgeItem], wish: str = ""
    ) -> list[Recipe]:
        from chef import generate_recipes as legacy_generate_recipes

        raw_recipes = await legacy_generate_recipes(
            [i.to_dict() for i in items], wish
        )
        return [Recipe.from_dict(r) for r in raw_recipes]


class GeminiPromoExtractor:
    """Извлекает акции со страниц газетки через Gemini Vision."""

    async def extract_from_images(
        self, store_name: str, image_jpegs: list[bytes], today_str: str
    ) -> list[Promo]:
        from vision import client

        prompt = (
            f"Сегодня {today_str}. Перед тобой первые {len(image_jpegs)} страниц актуальной газетки "
            f"польского магазина {store_name} с сайта Blix.\n"
            "Выпиши от 10 до 14 САМЫХ ВЫГОДНЫХ акций на продукты питания "
            "(приоритет: курица, индейка, мясо, рыба, яйца, творог, сыр, скир/йогурты, молоко, затем овощи, фрукты, крупы).\n\n"
            "ПРАВИЛА:\n"
            "1. Бери ТОЛЬКО то, что реально видно на картинках. Не выдумывай цены.\n"
            "2. Игнорируй бытовую химию, корм, посуду, одежду и алкоголь. Если еды нет — верни пустой список.\n"
            "3. Пиши названия и условия на естественном русском (никаких 'курчак', 'лузэм' и длинных польских фраз — кратко 'с картой' / 'Lidl Plus').\n"
            "4. Не дублируй количество штук одновременно в price_unit и promo_condition.\n"
            "5. Отсортируй так, чтобы высокобелковые продукты шли первыми."
        )
        parts = [types.Part.from_bytes(data=b, mime_type="image/jpeg") for b in image_jpegs]
        parts.append(prompt)

        parsed = await call_gemini_with_fallback(client, parts, PromoScanSchema)
        results: list[Promo] = []
        for item in parsed.promos:
            if item.promo_price is None and not any(
                m in item.promo_type.lower()
                for m in ("1+1", "2+1", "3+1", "gratis", "%", "taniej", "zł", "zl")
            ):
                continue
            results.append(
                Promo(
                    product_name=item.product_name,
                    promo_type=item.promo_type,
                    promo_price=item.promo_price,
                    regular_price=item.regular_price,
                    price_unit=item.price_unit,
                    promo_condition=item.promo_condition,
                    valid_until=item.valid_until,
                    protein_100g=item.protein_100g,
                )
            )
        return results