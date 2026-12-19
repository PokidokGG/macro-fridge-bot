from typing import Protocol
from app.domain.models import FridgeItem, Promo, PromoFetchResult, Recipe, ScanResult


class LLMGateway(Protocol):
    async def analyze_photo(
        self,
        raw_bytes: bytes,
        existing_items: list[FridgeItem],
        caption: str | None = None,
    ) -> ScanResult: ...

    async def parse_eaten_text(
        self, text: str, existing_items: list[FridgeItem]
    ) -> ScanResult: ...

    async def generate_recipes(
        self, items: list[FridgeItem], wish: str = ""
    ) -> list[Recipe]: ...


class PromoExtractor(Protocol):
    async def extract_from_images(
        self, store_name: str, image_jpegs: list[bytes], today_str: str
    ) -> list[Promo]: ...


class PromoProvider(Protocol):
    async def fetch_promos(
        self, known_leaflet_id: str | None = None
    ) -> PromoFetchResult: ...