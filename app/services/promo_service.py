import asyncio
from typing import Protocol
from app.domain.models import Promo, PromosResponse, StoreInfo
from app.domain.rules import enrich_promos_with_fridge
from app.ports.providers import PromoProvider
from app.ports.repositories import FridgeRepo, PromoRepo


class PromoProviderRegistry(Protocol):
    def list_stores(self) -> list[StoreInfo]: ...
    def get_store(self, store_key: str) -> StoreInfo | None: ...
    def get_provider(self, store_key: str) -> PromoProvider: ...


class PromoService:
    """Управляет кэшем, Singleflight-локом на магазин и обогащением остатками."""

    def __init__(
        self,
        promo_repo: PromoRepo,
        fridge_repo: FridgeRepo,
        registry: PromoProviderRegistry,
        cache_hours: int = 12,
    ):
        self._promo_repo = promo_repo
        self._fridge_repo = fridge_repo
        self._registry = registry
        self._cache_hours = cache_hours
        self._locks: dict[str, asyncio.Lock] = {}

    def list_stores(self) -> list[StoreInfo]:
        return self._registry.list_stores()

    def get_store(self, store_key: str) -> StoreInfo | None:
        return self._registry.get_store(store_key)

    def _lock_for(self, store_key: str) -> asyncio.Lock:
        if store_key not in self._locks:
            self._locks[store_key] = asyncio.Lock()
        return self._locks[store_key]

    async def get_promos(
        self, user_id: int, store_key: str, refresh: bool = False
    ) -> PromosResponse:
        store = self._registry.get_store(store_key)
        if not store:
            raise KeyError(f"Магазин не найден: {store_key}")

        promos: list[Promo] = []
        from_cache = False

        if not refresh:
            cached = await self._promo_repo.get_cached(store.name, self._cache_hours)
            if cached:
                promos = cached
                from_cache = True

        if not promos:
            async with self._lock_for(store_key):
                if not refresh:
                    cached = await self._promo_repo.get_cached(
                        store.name, self._cache_hours
                    )
                    if cached:
                        promos = cached
                        from_cache = True

                if not promos:
                    long_cached = await self._promo_repo.get_cached(
                        store.name, max_age_hours=24 * 30
                    )
                    known_lid = long_cached[0].leaflet_id if long_cached else None

                    provider = self._registry.get_provider(store_key)
                    result = await provider.fetch_promos(known_leaflet_id=known_lid)

                    if result.unchanged and long_cached:
                        promos = long_cached
                        from_cache = True
                    elif result.promos:
                        await self._promo_repo.save_all(store.name, result.promos)
                        promos = result.promos

        fridge_items = await self._fridge_repo.get_all(user_id)
        enriched = enrich_promos_with_fridge(promos, fridge_items)

        return PromosResponse(
            stores=self._registry.list_stores(),
            active_store=store_key,
            store_name=store.name,
            leaflet_id=enriched[0].promo.leaflet_id if enriched else None,
            from_cache=from_cache,
            promos=enriched,
        )