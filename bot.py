import asyncio
import logging

from aiogram.types import MenuButtonWebApp, WebAppInfo

from app.config import Settings
from app.container import build_container
from app.interfaces.bot.bot_factory import create_bot, create_dispatcher

logging.basicConfig(level=logging.INFO)


async def main() -> None:
    settings = Settings.from_env()
    container = build_container(settings)
    await container.db.init()

    bot = create_bot(settings)
    dp = create_dispatcher(container)

    if settings.has_valid_webapp_url:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(
                text="MacroFridge",
                web_app=WebAppInfo(url=settings.webapp_url),
            )
        )
        logging.info("Mini App привязано к кнопке меню: %s", settings.webapp_url)

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())