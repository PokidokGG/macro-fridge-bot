import aiosqlite
from collections import defaultdict

DB_PATH = "fridge.db"


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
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
        await db.commit()


async def upsert_fridge_items(user_id: int, items: list[dict]):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,)
        )
        for item in items:
            if not item.get("is_food", True):
                continue
            name = item["canonical_name"].strip().capitalize()
            await db.execute(
                """
                INSERT INTO fridge_items (
                    user_id, canonical_name, category, quantity, unit,
                    kcal_100g, protein_100g, fat_100g, carbs_100g
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, canonical_name) DO UPDATE SET
                    quantity = fridge_items.quantity + excluded.quantity,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    user_id,
                    name,
                    item["category"],
                    item["quantity"],
                    item["unit"],
                    item["kcal_100g"],
                    item["protein_100g"],
                    item["fat_100g"],
                    item["carbs_100g"],
                ),
            )
        await db.commit()


async def get_fridge_items(user_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT canonical_name, category, quantity, unit, protein_100g, kcal_100g
            FROM fridge_items
            WHERE user_id = ? AND quantity > 0
            ORDER BY category, canonical_name
            """,
            (user_id,),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def save_receipt_transactions(
    user_id: int, store_name: str, items: list[dict], fallback_total: float | None
):
    """Сохраняет расходы с чека в разрезе категорий продуктов."""
    category_totals: dict[str, float] = defaultdict(float)

    for item in items:
        price = item.get("price") or 0.0
        if price > 0:
            category_totals[item["category"]] += float(price)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,)
        )
        if category_totals:
            for category, amount in category_totals.items():
                await db.execute(
                    """
                    INSERT INTO transactions (user_id, store_name, total_amount, category)
                    VALUES (?, ?, ?, ?)
                    """,
                    (user_id, store_name or "Магазин", round(amount, 2), category),
                )
        elif fallback_total and fallback_total > 0:
            await db.execute(
                """
                INSERT INTO transactions (user_id, store_name, total_amount, category)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, store_name or "Магазин", round(fallback_total, 2), "other"),
            )
        await db.commit()


async def get_weekly_stats(user_id: int) -> list[dict]:
    """Возвращает расходы по категориям за последние 7 дней."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT category, SUM(total_amount) as spent
            FROM transactions
            WHERE user_id = ? AND created_at >= datetime('now', '-7 days')
            GROUP BY category
            ORDER BY spent DESC
            """,
            (user_id,),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]