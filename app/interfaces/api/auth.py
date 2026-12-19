import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl
from fastapi import HTTPException

from app.config import Settings


class TelegramAuthVerifier:
    def __init__(self, settings: Settings):
        self._settings = settings

    def verify(self, init_data: str) -> dict:
        if not init_data:
            if self._settings.dev_user_id is not None:
                return {"id": self._settings.dev_user_id, "first_name": "Dev", "photo_url": None}
            raise HTTPException(status_code=401, detail="Открой приложение внутри Telegram")

        if not self._settings.bot_token:
            raise HTTPException(status_code=500, detail="Сервер не настроен")

        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = parsed.pop("hash", None)
        if not received_hash:
            raise HTTPException(status_code=401, detail="Отсутствует подпись Telegram")

        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret_key = hmac.new(
            b"WebAppData", self._settings.bot_token.encode("utf-8"), hashlib.sha256
        ).digest()
        computed_hash = hmac.new(
            secret_key, data_check_string.encode("utf-8"), hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(computed_hash, received_hash):
            raise HTTPException(status_code=401, detail="Невалидная подпись Telegram")

        auth_date = int(parsed.get("auth_date", "0") or "0")
        if auth_date and (time.time() - auth_date > 86400 * 3):
            raise HTTPException(status_code=401, detail="Сессия устарела, переоткрой приложение")

        user_json = parsed.get("user")
        if not user_json:
            raise HTTPException(status_code=401, detail="В initData нет пользователя")
        return json.loads(user_json)