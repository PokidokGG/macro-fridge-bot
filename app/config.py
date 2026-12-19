from dataclasses import dataclass
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    bot_token: str = ""
    webapp_url: str = ""
    db_path: str = "fridge.db"
    dev_user_id: int | None = None
    webapp_dir: Path = BASE_DIR / "webapp"
    promo_cache_hours: int = 12
    pending_ttl_seconds: int = 3600

    @property
    def has_valid_webapp_url(self) -> bool:
        return self.webapp_url.startswith("https://")

    @classmethod
    def from_env(cls) -> "Settings":
        raw_dev = os.getenv("DEV_USER_ID", "").strip()
        dev_id = int(raw_dev) if raw_dev.isdigit() else None
        return cls(
            bot_token=os.getenv("BOT_TOKEN", "").strip(),
            webapp_url=os.getenv("WEBAPP_URL", "").strip(),
            db_path=os.getenv("DB_PATH", "fridge.db").strip() or "fridge.db",
            dev_user_id=dev_id,
        )