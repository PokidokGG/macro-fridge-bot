import asyncio
import logging
from pydantic import BaseModel, Field
from google.genai import types
from google.genai.errors import ServerError, ClientError

from vision import client, MODELS_FALLBACK_CHAIN, DetectedProduct


class TextMealResult(BaseModel):
    meal_name: str = Field(description="Краткое название приёма пищи")
    items: list[DetectedProduct]


class RecipeOption(BaseModel):
    title: str = Field(description="Название блюда")
    cook_time_min: int = Field(description="Время готовки в минутах")
    instructions: str = Field(description="Краткий пошаговый рецепт на 3-5 предложений")
    ingredients: list[DetectedProduct] = Field(
        description="Список ингредиентов строго из холодильника пользователя с точными canonical_name и unit"
    )


class RecipesResponse(BaseModel):
    recipes: list[RecipeOption]


async def parse_eaten_text(text: str, existing_items: list[dict]) -> dict:
    """Разбирает сообщение вида 'съел 3 яйца и 200г курицы' в список для списания."""
    existing_str = (
        ", ".join(
            f"{i['canonical_name']} ({i['quantity']:.0f} {i['unit']})"
            for i in existing_items
        )
        if existing_items
        else "холодильник пуст"
    )

    prompt = (
        "Пользователь написал, что он съел или использовал в готовке.\n"
        f"Текущие продукты в холодильнике: [{existing_str}].\n"
        f"Сообщение пользователя: «{text}».\n\n"
        "Извлеки список съеденных продуктов и их количество. "
        "Если продукт есть в холодильнике, используй ТОЧНО такое же canonical_name и unit (g, ml или pcs). "
        "Укажи КБЖВ на 100г/100мл или 1 шт (для pcs)."
    )

    last_error = None
    for model_name in MODELS_FALLBACK_CHAIN:
        for attempt in range(1, 3):
            try:
                response = await client.aio.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=TextMealResult,
                        temperature=0.1,
                    ),
                )
                return TextMealResult.model_validate_json(response.text).model_dump()
            except (ServerError, ClientError) as e:
                last_error = e
                logging.warning(f"Модель {model_name} недоступна ({attempt}/2): {e}")
                await asyncio.sleep(1.5)

    raise last_error


async def generate_recipes(existing_items: list[dict], user_wish: str = "") -> list[dict]:
    """Генерирует 2 быстрых рецепта под запрос пользователя строго из имеющихся продуктов."""
    existing_str = ", ".join(
        f"{i['canonical_name']} — {i['quantity']:.0f} {i['unit']} (Б: {i['protein_100g']}г, {i['kcal_100g']} ккал)"
        for i in existing_items
    )
    wish_str = user_wish.strip() or "сбалансированный приём пищи с высоким содержанием белка за 15-20 минут"

    prompt = (
        "Ты — шеф-повар и спортивный нутрициолог. Придумай 2 разных, вкусных и быстрых рецепта.\n"
        f"Пожелание пользователя: «{wish_str}».\n"
        f"Доступные продукты в холодильнике: [{existing_str}].\n\n"
        "Жёсткие правила:\n"
        "1. Используй ТОЛЬКО продукты из списка выше (кроме базовых специй, соли и воды — их в ingredients не включай).\n"
        "2. Не превышай доступное количество продуктов в холодильнике.\n"
        "3. В поле ingredients укажи ТОЧНО те же canonical_name и unit, что в списке холодильника, чтобы их можно было списать."
    )

    last_error = None
    for model_name in MODELS_FALLBACK_CHAIN:
        for attempt in range(1, 3):
            try:
                response = await client.aio.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=RecipesResponse,
                        temperature=0.4,
                    ),
                )
                result = RecipesResponse.model_validate_json(response.text)
                return [r.model_dump() for r in result.recipes]
            except (ServerError, ClientError) as e:
                last_error = e
                logging.warning(f"Модель {model_name} недоступна ({attempt}/2): {e}")
                await asyncio.sleep(1.5)

    raise last_error