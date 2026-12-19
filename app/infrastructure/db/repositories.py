from collections import defaultdict
from datetime import datetime, timedelta
import json
import logging
import time
from typing import Any

from app.domain.models import (
    DailyProgress,
    ExpenseStat,
    FridgeItem,
    MealRecord,
    Promo,
    ScanItem,
)
from app.domain.rules import (
    calc_macros,
    normalize_name,
    normalize_unit_and_qty,
)
from app.infrastructure.db.sqlite_db import SQLiteDatabase

logger = logging.getLogger(__name__)


def _row_to_fridge_item(row: Any) -> FridgeItem:
    return FridgeItem(
        id=row["id"],
        canonical_name=row["canonical_name"],
        category=row["category"],
        quantity=row["quantity"],
        unit=row["unit"],
        kcal_100g=row["kcal_100g"],
        protein_100g=row["protein_100g"],
        fat_100g=row["fat_100g"],
        carbs_100g=row["carbs_100g"],
    )


class SQLiteUserRepo:
    def __init__(self, db: SQLiteDatabase):
        self._db = db

    async def set_goals(
        self, user_id: int, protein_goal: float, kcal_goal: float
    ) -> None:
        async with self._db.connect() as conn:
            await conn.execute(
                """
                INSERT INTO users (user_id, daily_protein_goal, daily_kcal_goal)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    daily_protein_goal = excluded.daily_protein_goal,
                    daily_kcal_goal = excluded.daily_kcal_goal
                """,
                (user_id, protein_goal, kcal_goal),
            )
            await conn.commit()


class SQLiteFridgeRepo:
    def __init__(self, db: SQLiteDatabase):
        self._db = db

    async def get_all(self, user_id: int) -> list[FridgeItem]:
        async with self._db.connect() as conn:
            cur = await conn.execute(
                """
                SELECT id, canonical_name, category, quantity, unit,
                       kcal_100g, protein_100g, fat_100g, carbs_100g
                FROM fridge_items
                WHERE user_id = ? AND quantity > 0
                ORDER BY category, canonical_name
                """,
                (user_id,),
            )
            rows = await cur.fetchall()
            return [_row_to_fridge_item(r) for r in rows]

    async def upsert_many(self, user_id: int, items: list[ScanItem]) -> int:
        food_items = [i for i in items if i.is_food]
        if not food_items:
            return 0

        async with self._db.connect() as conn:
            await self._db.ensure_user(conn, user_id)
            for item in food_items:
                qty, unit = normalize_unit_and_qty(item.quantity, item.unit)
                base_name = normalize_name(item.canonical_name)

                cur = await conn.execute(
                    "SELECT id, unit FROM fridge_items "
                    "WHERE user_id = ? AND LOWER(canonical_name) = LOWER(?)",
                    (user_id, base_name),
                )
                existing = await cur.fetchone()

                if existing and normalize_unit_and_qty(1, existing["unit"])[1] == unit:
                    await conn.execute(
                        "UPDATE fridge_items SET quantity = quantity + ?, "
                        "unit = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (qty, unit, existing["id"]),
                    )
                    continue

                if existing:
                    target_name = f"{base_name} ({unit})"
                    logger.warning(
                        "Unit mismatch for '%s': stored=%s, incoming=%s -> '%s'",
                        base_name,
                        existing["unit"],
                        unit,
                        target_name,
                    )
                else:
                    target_name = base_name

                await conn.execute(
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
                        target_name,
                        item.category,
                        qty,
                        unit,
                        item.kcal_100g,
                        item.protein_100g,
                        item.fat_100g,
                        item.carbs_100g,
                    ),
                )
            await conn.commit()
        return len(food_items)

    async def deduct_and_log_meal(
        self, user_id: int, items: list[ScanItem], meal_name: str
    ) -> dict[str, float]:
        totals = {"kcal": 0.0, "protein": 0.0, "fat": 0.0, "carbs": 0.0}

        async with self._db.connect() as conn:
            await self._db.ensure_user(conn, user_id)
            for item in items:
                macros = calc_macros(item)
                totals["kcal"] += macros.kcal
                totals["protein"] += macros.protein
                totals["fat"] += macros.fat
                totals["carbs"] += macros.carbs

                qty, unit = normalize_unit_and_qty(item.quantity, item.unit)
                if qty <= 0:
                    continue

                base_name = normalize_name(item.canonical_name)
                cur = await conn.execute(
                    "SELECT id, unit FROM fridge_items "
                    "WHERE user_id = ? AND LOWER(canonical_name) = LOWER(?)",
                    (user_id, base_name),
                )
                existing = await cur.fetchone()
                if not existing:
                    continue

                _, ex_unit = normalize_unit_and_qty(1, existing["unit"])
                if ex_unit != unit:
                    logger.warning(
                        "Skipping deduction for '%s': stored=%s, meal=%s",
                        base_name,
                        ex_unit,
                        unit,
                    )
                    continue

                await conn.execute(
                    "UPDATE fridge_items SET quantity = MAX(0, quantity - ?), "
                    "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (qty, existing["id"]),
                )

            await conn.execute(
                "DELETE FROM fridge_items WHERE user_id = ? AND quantity <= 0",
                (user_id,),
            )
            rounded = {k: round(v, 1) for k, v in totals.items()}
            await conn.execute(
                """
                INSERT INTO daily_intake (user_id, meal_name, kcal, protein, fat, carbs)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    meal_name,
                    rounded["kcal"],
                    rounded["protein"],
                    rounded["fat"],
                    rounded["carbs"],
                ),
            )
            await conn.commit()
        return rounded

    async def update_quantity(
        self, user_id: int, item_id: int, quantity: float
    ) -> FridgeItem | None:
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "UPDATE fridge_items SET quantity = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND user_id = ?",
                (round(quantity, 1), item_id, user_id),
            )
            await conn.commit()
            if cur.rowcount == 0:
                return None

            row_cur = await conn.execute(
                """
                SELECT id, canonical_name, category, quantity, unit,
                       kcal_100g, protein_100g, fat_100g, carbs_100g
                FROM fridge_items WHERE id = ? AND user_id = ?
                """,
                (item_id, user_id),
            )
            row = await row_cur.fetchone()
            return _row_to_fridge_item(row) if row else None

    async def delete(self, user_id: int, item_id: int) -> bool:
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "DELETE FROM fridge_items WHERE id = ? AND user_id = ?",
                (item_id, user_id),
            )
            await conn.commit()
            return cur.rowcount > 0


class SQLiteMealRepo:
    def __init__(self, db: SQLiteDatabase):
        self._db = db

    async def get_today_progress(self, user_id: int) -> DailyProgress:
        async with self._db.connect() as conn:
            await self._db.ensure_user(conn, user_id)
            user_cur = await conn.execute(
                "SELECT daily_protein_goal, daily_kcal_goal FROM users WHERE user_id = ?",
                (user_id,),
            )
            user_row = await user_cur.fetchone()

            intake_cur = await conn.execute(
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
            return DailyProgress(
                kcal=round(intake_row["kcal"], 1),
                protein=round(intake_row["protein"], 1),
                fat=round(intake_row["fat"], 1),
                carbs=round(intake_row["carbs"], 1),
                protein_goal=user_row["daily_protein_goal"],
                kcal_goal=user_row["daily_kcal_goal"],
            )

    async def get_today_meals(self, user_id: int) -> list[MealRecord]:
        async with self._db.connect() as conn:
            cur = await conn.execute(
                """
                SELECT id, meal_name, kcal, protein, fat, carbs,
                       strftime('%H:%M', eaten_at, 'localtime') as time_str
                FROM daily_intake
                WHERE user_id = ? AND date(eaten_at, 'localtime') = date('now', 'localtime')
                ORDER BY id DESC
                """,
                (user_id,),
            )
            rows = await cur.fetchall()
            return [
                MealRecord(
                    id=r["id"],
                    meal_name=r["meal_name"] or "Приём пищи",
                    kcal=r["kcal"],
                    protein=r["protein"],
                    fat=r["fat"],
                    carbs=r["carbs"],
                    time_str=r["time_str"] or "",
                )
                for r in rows
            ]

    async def delete_today_meal(self, user_id: int, meal_id: int) -> bool:
        async with self._db.connect() as conn:
            cur = await conn.execute(
                """
                DELETE FROM daily_intake
                WHERE id = ? AND user_id = ?
                  AND date(eaten_at, 'localtime') = date('now', 'localtime')
                """,
                (meal_id, user_id),
            )
            await conn.commit()
            return cur.rowcount > 0


class SQLiteExpenseRepo:
    def __init__(self, db: SQLiteDatabase):
        self._db = db

    async def save_receipt(
        self,
        user_id: int,
        store_name: str,
        items: list[ScanItem],
        fallback_total: float | None,
    ) -> None:
        category_totals: dict[str, float] = defaultdict(float)
        for item in items:
            if item.price and item.price > 0:
                category_totals[item.category] += float(item.price)

        async with self._db.connect() as conn:
            await self._db.ensure_user(conn, user_id)
            if category_totals:
                for category, amount in category_totals.items():
                    await conn.execute(
                        "INSERT INTO transactions (user_id, store_name, total_amount, category) "
                        "VALUES (?, ?, ?, ?)",
                        (user_id, store_name or "Магазин", round(amount, 2), category),
                    )
            elif fallback_total and fallback_total > 0:
                await conn.execute(
                    "INSERT INTO transactions (user_id, store_name, total_amount, category) "
                    "VALUES (?, ?, ?, ?)",
                    (user_id, store_name or "Магазин", round(fallback_total, 2), "other"),
                )
            await conn.commit()

    async def get_weekly_stats(self, user_id: int) -> list[ExpenseStat]:
        async with self._db.connect() as conn:
            cur = await conn.execute(
                """
                SELECT category, SUM(total_amount) as spent
                FROM transactions
                WHERE user_id = ?
                  AND datetime(created_at, 'localtime') >= datetime('now', 'localtime', '-7 days')
                GROUP BY category
                ORDER BY spent DESC
                """,
                (user_id,),
            )
            rows = await cur.fetchall()
            return [ExpenseStat(category=r["category"], spent=r["spent"]) for r in rows]


class SQLitePromoRepo:
    def __init__(self, db: SQLiteDatabase):
        self._db = db

    async def save_all(self, store_name: str, promos: list[Promo]) -> None:
        now_iso = datetime.now().isoformat()
        async with self._db.connect() as conn:
            await conn.execute("DELETE FROM promos WHERE store_name = ?", (store_name,))
            for p in promos:
                await conn.execute(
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
                        p.product_name,
                        p.promo_price,
                        p.regular_price,
                        p.promo_type,
                        p.price_unit,
                        p.promo_condition,
                        p.valid_until,
                        p.protein_100g,
                        now_iso,
                        p.leaflet_id,
                    ),
                )
            await conn.commit()

    async def get_cached(self, store_name: str, max_age_hours: int) -> list[Promo]:
        async with self._db.connect() as conn:
            cur = await conn.execute(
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
            rows = await cur.fetchall()

        if not rows or not rows[0]["fetched_at"] or not rows[0]["leaflet_id"]:
            return []

        try:
            fetched_dt = datetime.fromisoformat(rows[0]["fetched_at"])
            if datetime.now() - fetched_dt > timedelta(hours=max_age_hours):
                return []
        except ValueError:
            return []

        return [
            Promo(
                product_name=r["product_name"],
                promo_price=r["promo_price"],
                regular_price=r["regular_price"],
                promo_type=r["promo_type"] or "",
                price_unit=r["price_unit"] or "",
                promo_condition=r["promo_condition"] or "",
                valid_until=r["valid_until"] or "",
                protein_100g=float(r["protein_100g"] or 0),
                leaflet_id=r["leaflet_id"] or "",
                fetched_at=r["fetched_at"],
            )
            for r in rows
        ]


class SQLitePendingStateRepo:
    """Хранит незавершённые подтверждения в SQLite — кнопки бота не ломаются после рестарта."""

    def __init__(self, db: SQLiteDatabase):
        self._db = db

    async def save(
        self,
        user_id: int,
        kind: str,
        payload: dict[str, Any] | list[Any],
        ttl_seconds: int = 3600,
    ) -> None:
        now = time.time()
        async with self._db.connect() as conn:
            await conn.execute("DELETE FROM pending_states WHERE expires_at < ?", (now,))
            await conn.execute(
                """
                INSERT INTO pending_states (user_id, kind, payload_json, expires_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, kind) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    expires_at = excluded.expires_at
                """,
                (user_id, kind, json.dumps(payload, ensure_ascii=False), now + ttl_seconds),
            )
            await conn.commit()

    async def get(self, user_id: int, kind: str) -> dict[str, Any] | list[Any] | None:
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT payload_json, expires_at FROM pending_states "
                "WHERE user_id = ? AND kind = ?",
                (user_id, kind),
            )
            row = await cur.fetchone()
            if not row:
                return None
            if row["expires_at"] < time.time():
                await conn.execute(
                    "DELETE FROM pending_states WHERE user_id = ? AND kind = ?",
                    (user_id, kind),
                )
                await conn.commit()
                return None
            return json.loads(row["payload_json"])

    async def pop(self, user_id: int, kind: str) -> dict[str, Any] | list[Any] | None:
        data = await self.get(user_id, kind)
        if data is not None:
            await self.delete(user_id, kind)
        return data

    async def delete(self, user_id: int, kind: str) -> None:
        async with self._db.connect() as conn:
            await conn.execute(
                "DELETE FROM pending_states WHERE user_id = ? AND kind = ?",
                (user_id, kind),
            )
            await conn.commit()