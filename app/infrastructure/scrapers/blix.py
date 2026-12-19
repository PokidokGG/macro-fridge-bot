import asyncio
from datetime import datetime
import html
from io import BytesIO
import logging
import re
import time
from typing import Callable

import aiohttp
from PIL import Image

from app.domain.models import Promo, PromoFetchResult, StoreInfo
from app.ports.providers import PromoExtractor, PromoProvider

logger = logging.getLogger(__name__)

MAX_PAGES_PER_SCAN = 6
MAX_VISION_ATTEMPTS = 4
SKIP_TTL_SECONDS = 24 * 3600

NON_FOOD_KEYWORDS = (
    "pełnoletn", "alkohol", "wino", "piwo", "wódk", "whisk", "szampan",
    "zabawk", "odzież", "moda", "ubrani", "narzędzi", "warsztat", "ogród",
    "kosmetyk", "książk", "katalog prezent", "dekoracj", "choink", "meble",
    "rtv", "agd", "parkside", "biedronka home", "non-food", "przemysłow",
)
FOOD_KEYWORDS = (
    "lada", "mięs", "wędlin", "ryb", "nabiał", "ser", "owoc", "warzyw",
    "śwież", "od czwartku", "od poniedziałku", "od środy", "od piątku",
    "od soboty", "tygodnia", "spożyw", "taniej", "aktualna", "od dziś", "smak",
)
HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
    "Referer": "https://blix.pl/",
}

DEFAULT_STORES: dict[str, StoreInfo] = {
    "biedronka": StoreInfo(
        key="biedronka", name="Biedronka", emoji="🐞", provider_type="blix", blix_slug="biedronka"
    ),
    "lidl": StoreInfo(
        key="lidl", name="Lidl", emoji="🔵", provider_type="blix", blix_slug="lidl"
    ),
}


def _extract_leaflet_candidates(page_html: str, store_slug: str) -> list[str]:
    pattern = re.compile(
        rf'<a\b([^>]*href=["\'][^"\']*?/sklep/{re.escape(store_slug)}/gazetka/(\d+)/?[^"\']*["\'][^>]*)>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    texts_by_id: dict[str, list[str]] = {}
    order: list[str] = []
    for m in pattern.finditer(page_html):
        attrs, lid, inner = m.group(1), m.group(2), m.group(3)
        if lid not in texts_by_id:
            texts_by_id[lid] = []
            order.append(lid)
        snippets = re.findall(
            r'(?:title|alt|aria-label)=["\']([^"\']+)["\']', attrs + " " + inner, re.I
        )
        inner_text = re.sub(r"<[^>]+>", " ", inner)
        trailing = page_html[m.end() : m.end() + 200].split("<a", 1)[0]
        trailing_text = re.sub(r"<[^>]+>", " ", trailing)
        combined = html.unescape(
            re.sub(r"\s+", " ", " ".join(snippets) + " " + inner_text + " " + trailing_text)
        ).strip().lower()
        if combined:
            texts_by_id[lid].append(combined)

    scored: list[tuple[int, int, str]] = []
    for idx, lid in enumerate(order):
        blob = " ".join(texts_by_id[lid])
        score = -100 if any(bad in blob for bad in NON_FOOD_KEYWORDS) else 0
        score += sum(10 for good in FOOD_KEYWORDS if good in blob)
        scored.append((-score, idx, lid))
    scored.sort()
    return [lid for _, _, lid in scored]


def _extract_leaflet_title(leaflet_html: str) -> str:
    chunks = []
    for pat in (
        r"<title[^>]*>(.*?)</title>",
        r"<h1[^>]*>(.*?)</h1>",
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']',
    ):
        m = re.search(pat, leaflet_html, re.IGNORECASE | re.DOTALL)
        if m:
            chunks.append(re.sub(r"<[^>]+>", " ", m.group(1)))
    return html.unescape(re.sub(r"\s+", " ", " ".join(chunks))).strip()


def _extract_leaflet_page_urls(leaflet_html: str, leaflet_id: str) -> list[str]:
    pattern = re.compile(
        rf'https://imgproxy\.blix\.pl/image/leaflet/{re.escape(leaflet_id)}/[^"\'\s<>)]+',
        re.IGNORECASE,
    )
    best_by_base: dict[str, tuple[int, str]] = {}
    for raw_u in pattern.findall(leaflet_html):
        u = html.unescape(raw_u)
        if "thumb" in u.lower():
            continue
        base = u.split("?", 1)[0]
        m_bucket = re.search(r"bucket=(\d+)", u)
        bucket = int(m_bucket.group(1)) if m_bucket else 0
        if base not in best_by_base or bucket > best_by_base[base][0]:
            best_by_base[base] = (bucket, u)
    return [pair[1] for pair in best_by_base.values()]


def _to_jpeg_bytes(raw: bytes, max_width: int = 1100, max_height: int = 1600) -> bytes:
    img = Image.open(BytesIO(raw))
    if img.mode in ("RGBA", "P", "LA"):
        img = img.convert("RGB")
    img.thumbnail((max_width, max_height))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=84)
    return buf.getvalue()


class BlixPromoProvider:
    def __init__(self, store: StoreInfo, extractor: PromoExtractor):
        self._store = store
        self._extractor = extractor
        self._skipped_until: dict[str, float] = {}

    def _is_skipped(self, lid: str) -> bool:
        now = time.monotonic()
        self._skipped_until = {k: v for k, v in self._skipped_until.items() if v > now}
        return lid in self._skipped_until

    def _mark_skipped(self, lid: str) -> None:
        self._skipped_until[lid] = time.monotonic() + SKIP_TTL_SECONDS

    async def _fetch_text(self, session: aiohttp.ClientSession, url: str) -> str:
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status == 200:
                    return await resp.text(errors="ignore")
                logger.warning("Blix HTTP %s for %s", resp.status, url)
        except Exception as e:
            logger.warning("Ошибка загрузки %s: %s", url, e)
        return ""

    async def _fetch_jpeg(self, session: aiohttp.ClientSession, url: str) -> bytes | None:
        try:
            async with session.get(
                url,
                headers={**HTTP_HEADERS, "Accept": "image/webp,image/jpeg,image/*,*/*;q=0.8"},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    return None
                raw = await resp.read()
                if len(raw) < 5000:
                    return None
                return await asyncio.to_thread(_to_jpeg_bytes, raw)
        except Exception as e:
            logger.warning("Ошибка загрузки страницы газетки %s: %s", url, e)
            return None

    async def fetch_promos(
        self, known_leaflet_id: str | None = None
    ) -> PromoFetchResult:
        slug = self._store.blix_slug
        today_str = datetime.now().strftime("%d.%m.%Y")
        vision_attempts = 0
        fallback: list[Promo] = []

        async with aiohttp.ClientSession(headers=HTTP_HEADERS) as session:
            shop_html = await self._fetch_text(session, f"https://blix.pl/sklep/{slug}/")
            if not shop_html:
                return PromoFetchResult(promos=[])

            candidates = _extract_leaflet_candidates(shop_html, slug)
            logger.info("[%s] Газеток: %s, топ-5: %s", self._store.name, len(candidates), candidates[:5])

            for lid in candidates[:10]:
                if self._is_skipped(lid):
                    continue
                if known_leaflet_id and lid == known_leaflet_id:
                    logger.info("[%s] Газетка #%s актуальна, пропуск Vision.", self._store.name, lid)
                    return PromoFetchResult(promos=[], unchanged=True)

                leaflet_html = await self._fetch_text(
                    session, f"https://blix.pl/sklep/{slug}/gazetka/{lid}/?pageNumber=1"
                )
                if not leaflet_html:
                    continue

                title_text = _extract_leaflet_title(leaflet_html)
                if any(bad in title_text.lower() for bad in NON_FOOD_KEYWORDS):
                    self._mark_skipped(lid)
                    continue

                urls = _extract_leaflet_page_urls(leaflet_html, lid)
                if len(urls) < 2 or vision_attempts >= MAX_VISION_ATTEMPTS:
                    continue

                downloaded = await asyncio.gather(
                    *[self._fetch_jpeg(session, u) for u in urls[:MAX_PAGES_PER_SCAN]]
                )
                jpegs = [b for b in downloaded if b]
                if not jpegs:
                    continue

                vision_attempts += 1
                extracted = await self._extractor.extract_from_images(
                    self._store.name, jpegs, today_str
                )
                tagged = [
                    Promo(
                        product_name=p.product_name,
                        promo_type=p.promo_type,
                        promo_price=p.promo_price,
                        regular_price=p.regular_price,
                        price_unit=p.price_unit,
                        promo_condition=p.promo_condition,
                        valid_until=p.valid_until,
                        protein_100g=p.protein_100g,
                        leaflet_id=lid,
                    )
                    for p in extracted
                ]

                if len(tagged) >= 2:
                    return PromoFetchResult(promos=tagged[:14])
                if tagged and not fallback:
                    fallback = tagged
                elif not extracted:
                    self._mark_skipped(lid)

        return PromoFetchResult(promos=fallback)


class PromoProviderFactory:
    """Factory + Registry: добавить новый тип источника акций можно без правок PromoService (OCP)."""

    def __init__(
        self,
        extractor: PromoExtractor,
        stores: dict[str, StoreInfo] | None = None,
    ):
        self._stores = stores or dict(DEFAULT_STORES)
        self._builders: dict[str, Callable[[StoreInfo], PromoProvider]] = {
            "blix": lambda store: BlixPromoProvider(store, extractor),
        }
        self._instances: dict[str, PromoProvider] = {}

    def register_builder(
        self, provider_type: str, builder: Callable[[StoreInfo], PromoProvider]
    ) -> None:
        self._builders[provider_type] = builder

    def list_stores(self) -> list[StoreInfo]:
        return list(self._stores.values())

    def get_store(self, store_key: str) -> StoreInfo | None:
        return self._stores.get(store_key)

    def get_provider(self, store_key: str) -> PromoProvider:
        if store_key not in self._instances:
            store = self._stores.get(store_key)
            if not store:
                raise KeyError(f"Магазин не найден: {store_key}")
            builder = self._builders.get(store.provider_type)
            if not builder:
                raise ValueError(f"Неизвестный провайдер: {store.provider_type}")
            self._instances[store_key] = builder(store)
        return self._instances[store_key]