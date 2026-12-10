"""Read-only product catalog lookup tools."""

from __future__ import annotations

import json

from ecom_agent.db.repository import EcomRepository
from ecom_agent.tools.validator import (
    GetProductDetailInput,
    ProductDetailOutput,
    ProductSummary,
    SearchProductsInput,
    SearchProductsOutput,
)


def execute_search_products(
    repo: EcomRepository,
    params: SearchProductsInput,
) -> SearchProductsOutput:
    """Search active SKUs by keyword, category, and max_price_cents."""
    total, rows = repo.search_products(
        keyword=params.keyword,
        category=params.category,
        max_price_cents=params.max_price_cents,
        limit=params.limit,
    )
    items = [
        ProductSummary(
            sku_id=row.sku_id,
            name=row.name,
            category=row.category,
            price_cents=row.price_cents,
            stock_qty=row.stock_qty,
            is_available=bool(row.is_active and row.stock_qty > 0),
        )
        for row in rows
    ]
    return SearchProductsOutput(total_matched=total, items=items)


def execute_get_product_detail(
    repo: EcomRepository,
    params: GetProductDetailInput,
) -> ProductDetailOutput:
    """Retrieve full specifications and stock info for a single SKU."""
    row = repo.get_product_detail(params.sku_id)
    if row is None or not row.is_active:
        return ProductDetailOutput(found=False, sku_id=params.sku_id)

    specs = json.loads(row.specs_json) if row.specs_json else {}
    warranty_days = 1095 if row.category == "显示器与桌面扩展" else (
        180 if row.category == "智能配件与线材" else 365
    )
    return_tag = "拆封无理由例外（见店内退换政策）" if "耳机" in row.name or "硬盘" in row.name else "支持7天无理由退货"

    return ProductDetailOutput(
        found=True,
        sku_id=row.sku_id,
        name=row.name,
        category=row.category,
        price_cents=row.price_cents,
        stock_qty=row.stock_qty,
        specs={str(k): str(v) for k, v in specs.items()},
        highlights=row.highlights or None,
        warranty_days=warranty_days,
        return_policy_tag=return_tag,
    )
