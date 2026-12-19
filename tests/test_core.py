import asyncio
from app.domain.models import (
    DailyProgress,
    FridgeItem,
    Promo,
    PromoFetchResult,
    ScanItem,
    ScanResult,
    StoreInfo,
)
from app.domain.rules import (
    calc_macros,
    enrich_promos_with_fridge,
    normalize_unit_and_qty,
)
from app.services.promo_service import PromoService
from app.services.scan_service import (
    FridgeScanStrategy,
    MealScanStrategy,
    ReceiptScanStrategy,
    ScanService,
)


def test_unit_normalization_and_macros():
    qty, unit = normalize_unit_and_qty(1.5, "кг")
    assert (qty, unit) == (1500.0, "g")
    item = ScanItem("Курица", "protein", 1.5, "кг", kcal_100g=110, protein_100g=22)
    m = calc_macros(item)
    assert m.kcal == 1650.0 and m.protein == 330.0


def test_promo_badge_does_not_confuse_carp_with_chicken():
    fridge = [FridgeItem(1, "Куриное филе", "protein", 150, "g", protein_100g=22)]
    promos = [
        Promo("Филе карпа", promo_price=1.79, regular_price=6.49, protein_100g=18),
        Promo("Куриное филе XXL", promo_price=12.99, regular_price=24.80, protein_100g=22),
    ]
    enriched = enrich_promos_with_fridge(promos, fridge)
    assert enriched[0].fridge_badge == "missing"  # не "low" как было раньше!
    assert enriched[0].discount_pct == 72
    assert enriched[1].fridge_badge == "low"
    assert enriched[1].discount_pct == 48


def test_scan_service_strategies_and_unit_mismatch():
    class FakeLLM:
        async def analyze_photo(self, raw_bytes, existing_items, caption=None):
            return ScanResult(
                image_type="meal",
                meal_name="Тест",
                items=[ScanItem("Яйца", "protein", 2, "pcs", kcal_100g=70, protein_100g=6)],
            )

        async def parse_eaten_text(self, text, existing_items):
            raise NotImplementedError

        async def generate_recipes(self, items, wish=""):
            raise NotImplementedError

    class FakeFridgeRepo:
        async def get_all(self, user_id):
            return [FridgeItem(1, "Яйца", "protein", 300, "g")]

        async def deduct_and_log_meal(self, user_id, items, meal_name):
            return {"kcal": 140.0, "protein": 12.0, "fat": 10.0, "carbs": 0.0}

        async def upsert_many(self, user_id, items):
            return len(items)

    class FakeMealRepo:
        async def get_today_progress(self, user_id):
            return DailyProgress(140, 12, 10, 0, 150, 2400)

    class FakeExpenseRepo:
        async def save_receipt(self, user_id, store_name, items, fallback_total):
            pass

    svc = ScanService(
        FakeLLM(),
        FakeFridgeRepo(),
        {
            "meal": MealScanStrategy(FakeFridgeRepo(), FakeMealRepo()),
            "fridge": FridgeScanStrategy(FakeFridgeRepo()),
            "receipt": ReceiptScanStrategy(FakeFridgeRepo(), FakeExpenseRepo()),
        },
    )
    scan, preview = asyncio.run(svc.preview_photo(1, b"img"))
    assert preview.items[0].unit_mismatch is True
    assert preview.total_macros.protein == 12.0
    outcome = asyncio.run(svc.confirm(1, scan))
    assert outcome.status == "meal_logged"


def test_promo_service_singleflight():
    calls = 0

    class FakePromoRepo:
        def __init__(self):
            self.data = {}

        async def save_all(self, store_name, promos):
            self.data[store_name] = promos

        async def get_cached(self, store_name, max_age_hours):
            return self.data.get(store_name, [])

    class FakeFridgeRepo:
        async def get_all(self, user_id):
            return []

    class FakeProvider:
        async def fetch_promos(self, known_leaflet_id=None):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)
            return PromoFetchResult([Promo("Скир", promo_price=2.99, protein_100g=11, leaflet_id="1")])

    class FakeRegistry:
        store = StoreInfo("lidl", "Lidl", "🔵")

        def list_stores(self):
            return [self.store]

        def get_store(self, key):
            return self.store if key == "lidl" else None

        def get_provider(self, key):
            return FakeProvider()

    svc = PromoService(FakePromoRepo(), FakeFridgeRepo(), FakeRegistry())

    async def run():
        return await asyncio.gather(
            svc.get_promos(1, "lidl"),
            svc.get_promos(1, "lidl"),
        )

    r1, r2 = asyncio.run(run())
    assert calls == 1
    assert len(r1.promos) == 1 and len(r2.promos) == 1