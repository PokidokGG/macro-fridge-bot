from aiogram import Bot, Dispatcher
from app.config import Settings
from app.container import AppContainer
from app.interfaces.bot.handlers import build_router


def create_bot(settings: Settings) -> Bot:
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN не задан в .env")
    return Bot(token=settings.bot_token)


def create_dispatcher(container: AppContainer) -> Dispatcher:
    dp = Dispatcher()
    dp.include_router(build_router(container))
    return dp