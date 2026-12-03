from __future__ import annotations

import logging
import time

import httpx

from src.config import Settings
from src.models import WinkAdjustItem, WinkAdjustStockRequest, WinkSyncPriceRequest

logger = logging.getLogger(__name__)

WINK_BASE_URL = "https://api.winktienda.com"

# Wink answers 200 even when an individual adjustment failed, so a ``failed``
# (or ``partial``) result has to be retried explicitly. One initial attempt plus
# three retries; ``replace`` is idempotent, so re-sending the same value is safe.
MAX_STOCK_ATTEMPTS = 4
STOCK_RETRY_DELAY_SECONDS = 1.0
RETRYABLE_RESULT_STATUSES = {"failed", "partial"}


class WinkStockUpdateError(RuntimeError):
    """Raised when Wink still reports a failed adjustment after all retries."""


def _adjustment_failed(result: dict) -> bool:
    """Return True if any per-item result reports ``failed`` or ``partial``."""
    return any(
        isinstance(row, dict) and row.get("status") in RETRYABLE_RESULT_STATUSES
        for row in (result.get("results") or [])
    )


def adjust_stock(sku: str, quantity: float, config: Settings) -> dict:
    """Call Wink adjust-stock-by-sku endpoint with the ``replace`` operation.

    The quantity is the absolute stock Holded reports (its ``available``
    availability), so Wink's existence is *set* to it instead of shifted by a
    delta. Re-sending the same value is idempotent.

    Rounded to the nearest unit and clamped at 0: Wink rejects negative values
    and would then drop the whole request instead of just this SKU.

    Wink can answer 200 while reporting the item as ``failed`` (or ``partial``)
    in ``results``. The request is attempted up to ``MAX_STOCK_ATTEMPTS`` times
    (one initial try plus three retries); if the last attempt still fails,
    ``WinkStockUpdateError`` is raised so the webhook answers 500 and Holded
    retries the delivery.
    """
    stock = max(0, int(round(quantity)))
    if stock != quantity:
        logger.info("Rounded stock for sku=%s from %s to %d", sku, quantity, stock)

    body = WinkAdjustStockRequest(
        items=[WinkAdjustItem(sku=sku, operation="replace", quantity=stock)],
        inventory_ids=config.wink_inventory_id_list,
    )

    result: dict = {}
    for attempt in range(1, MAX_STOCK_ATTEMPTS + 1):
        with httpx.Client(timeout=10) as client:
            response = client.post(
                f"{WINK_BASE_URL}/product-inventory/adjust-stock-by-sku",
                headers={
                    "x-api-key": config.wink_api_key,
                    "Content-Type": "application/json",
                },
                content=body.model_dump_json(),
            )

        response.raise_for_status()
        result = response.json()
        logger.info(
            "Wink adjust-stock response (attempt %d/%d): %s",
            attempt,
            MAX_STOCK_ATTEMPTS,
            result,
        )

        if not _adjustment_failed(result):
            return result

        logger.warning(
            "Wink stock update for sku=%s failed on attempt %d/%d: %s",
            sku,
            attempt,
            MAX_STOCK_ATTEMPTS,
            result,
        )
        if attempt < MAX_STOCK_ATTEMPTS:
            time.sleep(STOCK_RETRY_DELAY_SECONDS)

    raise WinkStockUpdateError(
        f"Wink did not apply stock for sku={sku} after {MAX_STOCK_ATTEMPTS} attempts: {result}"
    )


def adjust_price(sku: str, price: float, config: Settings) -> dict:
    """Call Wink update-price-by-sku endpoint.

    The price is absolute, not a delta, so re-sending the same value is idempotent.
    """
    logger.info("Updating price for sku=%s to price=%s", sku, price)

    body = WinkSyncPriceRequest(
        sku=sku,
        price=price,
        inventory_ids=config.wink_inventory_id_list,
    )

    with httpx.Client(timeout=10) as client:
        response = client.post(
            f"{WINK_BASE_URL}/product-inventory/update-price-by-sku",
            headers={
                "x-api-key": config.wink_api_key,
                "Content-Type": "application/json",
            },
            content=body.model_dump_json(),
        )

    response.raise_for_status()
    result = response.json()
    logger.info("Wink update-price response: %s", result)
    return result
