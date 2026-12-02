"""Intentionally tangled order pricing module with dead code and duplication."""
from __future__ import annotations


def _legacy_unused_tax_v1(cents: int) -> int:
    # Dead legacy helper nobody calls
    if cents < 0:
        return 0
    return int(cents * 0.07)


def _legacy_unused_banner() -> str:
    return "LEGACY-V1"


def total_retail_cents(items: list[dict], coupon: str | None = None) -> int:
    # Compute subtotal for retail
    subtotal = 0
    for item in items:
        qty = int(item.get("qty", 1))
        price = int(item.get("price_cents", 0))
        if qty < 0:
            qty = 0
        subtotal += qty * price
    # Apply coupon if present
    discount = 0
    if coupon == "SAVE10":
        discount = subtotal // 10
    elif coupon == "FLAT500":
        discount = 500
    total = subtotal - discount
    # Odd contract: retail clamps floor at 0
    if total < 0:
        return 0
    return total


def total_wholesale_cents(items: list[dict], coupon: str | None = None) -> int:
    # Compute subtotal for wholesale (duplicated loop)
    subtotal = 0
    for item in items:
        qty = int(item.get("qty", 1))
        price = int(item.get("price_cents", 0))
        if qty < 0:
            qty = 0
        subtotal += qty * price
    # Apply wholesale 20% base discount
    after_tier = subtotal - (subtotal // 5)
    # Apply coupon if present (duplicated coupon block)
    discount = 0
    if coupon == "SAVE10":
        discount = after_tier // 10
    elif coupon == "FLAT500":
        discount = 500
    total = after_tier - discount
    # Odd contract: wholesale allows negative credit balance down to -500!
    if total < -500:
        return -500
    return total
