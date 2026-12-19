from typing import Protocol
from app.domain.models import (
    ConfirmOutcome,
    FridgeItem,
    MacroNutrients,
    ScanPreview,
    ScanPreviewItem,
    ScanResult,
)
from app.domain.rules import (
    calc_macros,
    index_fridge_by_name,
    normalize_unit_and_qty,
    sum_macros,
)
from app.ports.providers import LLMGateway
from app.ports.repositories import ExpenseRepo, FridgeRepo, MealRepo


class ScanActionStrategy(Protocol):
    """Strategy Pattern: обработка каждого image_type без веток if/elif."""

    def build_preview(
        self, scan: ScanResult, fridge_index: dict[str, FridgeItem]
    ) -> ScanPreview: ...

    async def confirm(self, user_id: int, scan: ScanResult) -> ConfirmOutcome: ...


def _build_preview_items(
    scan: ScanResult, fridge_index: dict[str, FridgeItem], deduct: bool
) -> list[ScanPreviewItem]:
    preview_items: list[ScanPreviewItem] = []
    for item in scan.items:
        key = item.canonical_name.strip().lower()
        existing = fridge_index.get(key)
        qty, unit = normalize_unit_and_qty(item.quantity, item.unit)
        macros = calc_macros(item)

        if existing:
            ex_qty, ex_unit = normalize_unit_and_qty(existing.quantity, existing.unit)
            mismatch = ex_unit != unit
            if mismatch:
                projected = ex_qty if deduct else qty
            else:
                projected = max(0.0, ex_qty - qty) if deduct else ex_qty + qty
            preview_items.append(
                ScanPreviewItem(
                    item=item,
                    in_fridge=True,
                    existing_qty=round(ex_qty, 1),
                    projected_qty=round(projected, 1),
                    macros=macros,
                    unit_mismatch=mismatch,
                )
            )
        else:
            preview_items.append(
                ScanPreviewItem(
                    item=item,
                    in_fridge=False,
                    existing_qty=0.0,
                    projected_qty=round(qty, 1),
                    macros=macros,
                )
            )
    return preview_items


class MealScanStrategy:
    def __init__(self, fridge_repo: FridgeRepo, meal_repo: MealRepo):
        self._fridge_repo = fridge_repo
        self._meal_repo = meal_repo

    def build_preview(
        self, scan: ScanResult, fridge_index: dict[str, FridgeItem]
    ) -> ScanPreview:
        return ScanPreview(
            image_type="meal",
            meal_name=scan.meal_name or "Приём пищи",
            items=_build_preview_items(scan, fridge_index, deduct=True),
            total_macros=sum_macros(scan.items),
        )

    async def confirm(self, user_id: int, scan: ScanResult) -> ConfirmOutcome:
        raw_macros = await self._fridge_repo.deduct_and_log_meal(
            user_id, scan.items, scan.meal_name or "Приём пищи"
        )
        progress = await self._meal_repo.get_today_progress(user_id)
        return ConfirmOutcome(
            status="meal_logged",
            macros=MacroNutrients(**raw_macros),
            progress=progress,
        )


class FridgeScanStrategy:
    def __init__(self, fridge_repo: FridgeRepo):
        self._fridge_repo = fridge_repo

    def build_preview(
        self, scan: ScanResult, fridge_index: dict[str, FridgeItem]
    ) -> ScanPreview:
        return ScanPreview(
            image_type="fridge",
            items=_build_preview_items(scan, fridge_index, deduct=False),
            total_macros=sum_macros(scan.items),
        )

    async def confirm(self, user_id: int, scan: ScanResult) -> ConfirmOutcome:
        count = await self._fridge_repo.upsert_many(user_id, scan.items)
        return ConfirmOutcome(status="fridge_updated", added_count=count)


class ReceiptScanStrategy:
    def __init__(self, fridge_repo: FridgeRepo, expense_repo: ExpenseRepo):
        self._fridge_repo = fridge_repo
        self._expense_repo = expense_repo

    def build_preview(
        self, scan: ScanResult, fridge_index: dict[str, FridgeItem]
    ) -> ScanPreview:
        return ScanPreview(
            image_type="receipt",
            store_name=scan.store_name or "Магазин",
            total_amount=scan.total_amount,
            items=_build_preview_items(scan, fridge_index, deduct=False),
            total_macros=sum_macros(scan.items),
        )

    async def confirm(self, user_id: int, scan: ScanResult) -> ConfirmOutcome:
        count = await self._fridge_repo.upsert_many(user_id, scan.items)
        await self._expense_repo.save_receipt(
            user_id, scan.store_name or "Магазин", scan.items, scan.total_amount
        )
        return ConfirmOutcome(status="receipt_saved", added_count=count)


class ScanService:
    def __init__(
        self,
        llm: LLMGateway,
        fridge_repo: FridgeRepo,
        strategies: dict[str, ScanActionStrategy],
    ):
        self._llm = llm
        self._fridge_repo = fridge_repo
        self._strategies = strategies

    def _get_strategy(self, image_type: str) -> ScanActionStrategy:
        strategy = self._strategies.get(image_type)
        if not strategy:
            raise ValueError(f"Неподдерживаемый тип скана: {image_type}")
        return strategy

    async def preview_photo(
        self, user_id: int, raw_bytes: bytes, caption: str | None = None
    ) -> tuple[ScanResult, ScanPreview]:
        existing = await self._fridge_repo.get_all(user_id)
        scan = await self._llm.analyze_photo(raw_bytes, existing, caption)
        preview = self._get_strategy(scan.image_type).build_preview(
            scan, index_fridge_by_name(existing)
        )
        return scan, preview

    async def preview_text_meal(
        self, user_id: int, text: str
    ) -> tuple[ScanResult, ScanPreview]:
        existing = await self._fridge_repo.get_all(user_id)
        scan = await self._llm.parse_eaten_text(text, existing)
        preview = self._get_strategy("meal").build_preview(
            scan, index_fridge_by_name(existing)
        )
        return scan, preview

    async def confirm(self, user_id: int, scan: ScanResult) -> ConfirmOutcome:
        return await self._get_strategy(scan.image_type).confirm(user_id, scan)