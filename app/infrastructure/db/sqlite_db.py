from contextlib import asynccontextmanager
import aiosqlite


class SQLiteDatabase:
    """Управляет соединениями SQLite с WAL, busy_timeout и миграциями."""

    def __init__(self, db_path: str):
        self._db_path = db_path

    @asynccontextmanager
    async def connect(self):
        async with aiosqlite.connect(self._db_path, timeout=5.0) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA busy_timeout=5000;")
            await db.execute("PRAGMA foreign_keys=ON;")
            yield db

    async def ensure_user(self, db: aiosqlite.Connection, user_id: int) -> None:
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,)
        )

    async def init(self) -> None:
        async with self.connect() as db:
            await db.execute("PRAGMA journal_mode=WAL;")
            await db.execute("PRAGMA synchronous=NORMAL;")

            await db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    daily_protein_goal REAL DEFAULT 150.0,
                    daily_kcal_goal REAL DEFAULT 2400.0
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS fridge_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    canonical_name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    unit TEXT NOT NULL,
                    kcal_100g REAL DEFAULT 0,
                    protein_100g REAL DEFAULT 0,
                    fat_100g REAL DEFAULT 0,
                    carbs_100g REAL DEFAULT 0,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(user_id, canonical_name)
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS daily_intake (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    meal_name TEXT,
                    kcal REAL DEFAULT 0,
                    protein REAL DEFAULT 0,
                    fat REAL DEFAULT 0,
                    carbs REAL DEFAULT 0,
                    eaten_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    store_name TEXT,
                    total_amount REAL,
                    category TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS promos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    store_name TEXT DEFAULT 'Biedronka',
                    product_name TEXT NOT NULL,
                    promo_price REAL,
                    promo_condition TEXT,
                    valid_until TEXT
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS pending_states (
                    user_id INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (user_id, kind)
                )
            """)
            for col_sql in (
                "ALTER TABLE promos ADD COLUMN protein_100g REAL DEFAULT 0",
                "ALTER TABLE promos ADD COLUMN fetched_at TEXT",
                "ALTER TABLE promos ADD COLUMN regular_price REAL",
                "ALTER TABLE promos ADD COLUMN promo_type TEXT",
                "ALTER TABLE promos ADD COLUMN price_unit TEXT",
                "ALTER TABLE promos ADD COLUMN leaflet_id TEXT",
            ):
                try:
                    await db.execute(col_sql)
                except Exception:
                    pass
            await db.commit()