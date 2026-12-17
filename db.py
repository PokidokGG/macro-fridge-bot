import aiosqlite
from collections import defaultdict
from datetime import datetime, timedelta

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
        for col_sql in [
            "ALTER TABLE promos ADD COLUMN protein_100g REAL DEFAULT 0",
            "ALTER TABLE promos ADD COLUMN fetched_at TEXT",
            "ALTER TABLE promos ADD COLUMN regular_price REAL",
            "ALTER TABLE promos ADD COLUMN promo_type TEXT",
            "ALTER TABLE promos ADD COLUMN price_unit TEXT",
            "ALTER TABLE promos ADD COLUMN leaflet_id TEXT",
        ]:
            try:
                await db.execute(col_sql)
            except Exception:
                pass

        await db.commit()


def calc_item_macros(item: dict) -> dict:
    """Считает КБЖВ для конкретного количества продукта (учитывая g/ml против pcs)."""
    qty = float(item.get("quantity", 0))
    multiplier = qty if item.get("unit") == "pcs" else qty / 100.0
    return {
        "kcal": round(float(item.get("kcal_100g", 0)) * multiplier, 1),
        "protein": round(float(item.get("protein_100g", 0)) * multiplier, 1),
        "fat": round(float(item.get("fat_100g", 0)) * multiplier, 1),
        "carbs": round(float(item.get("carbs_100g", 0)) * multiplier, 1),
    }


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


async def deduct_fridge_items(
    user_id: int, items: list[dict], meal_name: str = "Приём пищи"
) -> dict:
    """Списывает использованные продукты из холодильника и записывает КБЖВ за день."""
    total_macros = {"kcal": 0.0, "protein": 0.0, "fat": 0.0, "carbs": 0.0}

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,)
        )
        for item in items:
            macros = calc_item_macros(item)
            for k in total_macros:
                total_macros[k] += macros[k]

            name = item["canonical_name"].strip().capitalize()
            qty = float(item.get("quantity", 0))
            if qty > 0:
                await db.execute(
                    """
                    UPDATE fridge_items
                    SET quantity = MAX(0, quantity - ?),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE user_id = ? AND LOWER(canonical_name) = LOWER(?)
                    """,
                    (qty, user_id, name),
                )

        await db.execute(
            "DELETE FROM fridge_items WHERE user_id = ? AND quantity <= 0",
            (user_id,),
        )

        await db.execute(
            """
            INSERT INTO daily_intake (user_id, meal_name, kcal, protein, fat, carbs)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                meal_name,
                round(total_macros["kcal"], 1),
                round(total_macros["protein"], 1),
                round(total_macros["fat"], 1),
                round(total_macros["carbs"], 1),
            ),
        )
        await db.commit()

    return {k: round(v, 1) for k, v in total_macros.items()}


async def get_fridge_items(user_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT id, canonical_name, category, quantity, unit,
                   kcal_100g, protein_100g, fat_100g, carbs_100g
            FROM fridge_items
            WHERE user_id = ? AND quantity > 0
            ORDER BY category, canonical_name
            """,
            (user_id,),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def update_fridge_item_quantity(
    user_id: int, item_id: int, quantity: float
) -> dict | None:
    """Обновляет остаток продукта; если <= 0, удаляет позицию."""
    async with aiosqlite.connect(DB_PATH) as db:
        if quantity <= 0:
            cur = await db.execute(
                "DELETE FROM fridge_items WHERE id = ? AND user_id = ?",
                (item_id, user_id),
            )
            await db.commit()
            if cur.rowcount == 0:
                return None
            return {"deleted": True, "id": item_id}

        cur = await db.execute(
            """
            UPDATE fridge_items
            SET quantity = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
            """,
            (round(quantity, 1), item_id, user_id),
        )
        await db.commit()
        if cur.rowcount == 0:
            return None

        db.row_factory = aiosqlite.Row
        row_cur = await db.execute(
            """
            SELECT id, canonical_name, category, quantity, unit,
                   kcal_100g, protein_100g, fat_100g, carbs_100g
            FROM fridge_items
            WHERE id = ? AND user_id = ?
            """,
            (item_id, user_id),
        )
        row = await row_cur.fetchone()
        return dict(row) if row else None


async def delete_fridge_item(user_id: int, item_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "DELETE FROM fridge_items WHERE id = ? AND user_id = ?",
            (item_id, user_id),
        )
        await db.commit()
        return cur.rowcount > 0


async def get_today_progress(user_id: int) -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,)
        )
        db.row_factory = aiosqlite.Row
        user_cur = await db.execute(
            "SELECT daily_protein_goal, daily_kcal_goal FROM users WHERE user_id = ?",
            (user_id,),
        )
        user_row = await user_cur.fetchone()

        intake_cur = await db.execute(
            """
            SELECT COALESCE(SUM(kcal), 0) as kcal,
                   COALESCE(SUM(protein), 0) as protein,
                   COALESCE(SUM(fat), 0) as fat,
                   COALESCE(SUM(carbs), 0) as carbs
            FROM daily_intake
            WHERE user_id = ? AND date(eaten_at, 'localtime') = date('now', 'localtime')
            """,
            (user_id,),
        )
        intake_row = await intake_cur.fetchone()

        return {
            "kcal": round(intake_row["kcal"], 1),
            "protein": round(intake_row["protein"], 1),
            "fat": round(intake_row["fat"], 1),
            "carbs": round(intake_row["carbs"], 1),
            "protein_goal": user_row["daily_protein_goal"],
            "kcal_goal": user_row["daily_kcal_goal"],
        }


async def get_today_meals(user_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT id, meal_name, kcal, protein, fat, carbs,
                   strftime('%H:%M', eaten_at, 'localtime') as time_str
            FROM daily_intake
            WHERE user_id = ? AND date(eaten_at, 'localtime') = date('now', 'localtime')
            ORDER BY id DESC
            """,
            (user_id,),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def delete_today_meal(user_id: int, meal_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            """
            DELETE FROM daily_intake
            WHERE id = ? AND user_id = ? AND date(eaten_at, 'localtime') = date('now', 'localtime')
            """,
            (meal_id, user_id),
        )
        await db.commit()
        return cur.rowcount > 0


async def set_user_goals(user_id: int, protein_goal: float, kcal_goal: float):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users (user_id, daily_protein_goal, daily_kcal_goal)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                daily_protein_goal = excluded.daily_protein_goal,
                daily_kcal_goal = excluded.daily_kcal_goal
            """,
            (user_id, protein_goal, kcal_goal),
        )
        await db.commit()


async def save_receipt_transactions(
    user_id: int, store_name: str, items: list[dict], fallback_total: float | None
):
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


async def save_promos(promos: list[dict], store_name: str = "Biedronka"):
    """Обновляет кэш акций магазина в базе вместе с leaflet_id."""
    now_iso = datetime.now().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM promos WHERE store_name = ?", (store_name,))
        for p in promos:
            await db.execute(
                """
                INSERT INTO promos (
                    store_name, product_name, promo_price, regular_price,
                    promo_type, price_unit, promo_condition, valid_until,
                    protein_100g, fetched_at, leaflet_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    store_name,
                    p["product_name"],
                    p.get("promo_price"),
                    p.get("regular_price"),
                    p.get("promo_type", ""),
                    p.get("price_unit", ""),
                    p.get("promo_condition", ""),
                    p.get("valid_until", ""),
                    p.get("protein_100g", 0.0),
                    now_iso,
                    p.get("leaflet_id", ""),
                ),
            )
        await db.commit()


async def get_cached_promos(
    store_name: str = "Biedronka", max_age_hours: int = 12
) -> list[dict]:
    """Возвращает свежие акции из базы, если они от реальной газетки Blix и не устарели."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT product_name, promo_price, regular_price, promo_type,
                   price_unit, promo_condition, valid_until, protein_100g,
                   fetched_at, leaflet_id
            FROM promos
            WHERE store_name = ?
            ORDER BY protein_100g DESC, id ASC
            """,
            (store_name,),
        )
        rows = [dict(r) for r in await cursor.fetchall()]

    if not rows or not rows[0].get("fetched_at") or not rows[0].get("leaflet_id"):
        return []

    try:
        fetched_dt = datetime.fromisoformat(rows[0]["fetched_at"])
        if datetime.now() - fetched_dt > timedelta(hours=max_age_hours):
            return []
    except ValueError:
        return []

    return rows