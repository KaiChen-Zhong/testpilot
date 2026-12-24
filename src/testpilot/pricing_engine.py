"""Realistic multi-rule order pricing, coupon, tax, and fulfillment state engine."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

OrderStatus = Literal[
    "draft",
    "pending_payment",
    "confirmed",
    "shipped",
    "delivered",
    "cancelled",
    "refunded",
]

VALID_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"pending_payment", "cancelled"},
    "pending_payment": {"confirmed", "cancelled"},
    "confirmed": {"shipped", "cancelled", "refunded"},
    "shipped": {"delivered", "refunded"},
    "delivered": {"refunded"},
    "cancelled": set(),
    "refunded": set(),
}

ALLOWED_TAX_REGIONS: dict[str, Decimal] = {
    "CN": Decimal("0.06"),
    "US": Decimal("0.08"),
    "EU": Decimal("0.20"),
    "ZERO": Decimal("0.00"),
}


class PricingError(ValueError):
    """Raised when pricing inputs violate business policy."""


class InvalidTransitionError(ValueError):
    """Raised when an order state transition violates fulfillment policy."""


@dataclass(frozen=True)
class OrderItem:
    sku: str
    unit_price_cents: int
    quantity: int
    category: str = "standard"


@dataclass(frozen=True)
class Coupon:
    code: str
    kind: Literal["percent", "fixed"]
    value: int
    min_subtotal_cents: int = 0
    max_discount_cents: int | None = None
    vip_only: bool = False
    stackable: bool = False


def _quantize_cents(amount: Decimal) -> int:
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def validate_item(item: OrderItem) -> None:
    if not item.sku or not item.sku.strip():
        raise PricingError("SKU must be a non-empty string")
    if type(item.unit_price_cents) is not int or item.unit_price_cents <= 0:
        raise PricingError("unit_price_cents must be a positive integer")
    if type(item.quantity) is not int or item.quantity < 1 or item.quantity > 100:
        raise PricingError("quantity must be an integer between 1 and 100")


def bulk_discount_rate(total_quantity: int, is_vip: bool) -> Decimal:
    if total_quantity >= 20:
        rate = Decimal("0.15")
    elif total_quantity >= 10:
        rate = Decimal("0.10")
    elif total_quantity >= 5:
        rate = Decimal("0.05")
    else:
        rate = Decimal("0.00")
    if is_vip:
        rate += Decimal("0.05")
    return min(rate, Decimal("0.25"))


def apply_coupons(
    subtotal_cents: int,
    coupons: list[Coupon],
    *,
    is_vip: bool = False,
) -> tuple[int, list[str]]:
    if not coupons:
        return 0, []
    if len(coupons) > 2:
        raise PricingError("At most 2 coupons can be applied to an order")
    seen_codes: set[str] = set()
    for coupon in coupons:
        if not coupon.code or not coupon.code.strip():
            raise PricingError("Coupon code must be non-empty")
        if coupon.code in seen_codes:
            raise PricingError(f"Duplicate coupon code: {coupon.code}")
        seen_codes.add(coupon.code)
        if coupon.vip_only and not is_vip:
            raise PricingError(f"Coupon {coupon.code} requires VIP membership")
        if coupon.kind == "percent" and (coupon.value <= 0 or coupon.value > 50):
            raise PricingError("Percent coupon value must be between 1 and 50")
        if coupon.kind == "fixed" and coupon.value <= 0:
            raise PricingError("Fixed coupon value must be positive")
        if subtotal_cents < coupon.min_subtotal_cents:
            raise PricingError(f"Subtotal below minimum for coupon {coupon.code}")

    if len(coupons) == 2 and not all(c.stackable for c in coupons):
        raise PricingError("Non-stackable coupons cannot be combined")

    remaining = subtotal_cents
    total_discount = 0
    applied: list[str] = []
    for coupon in coupons:
        if coupon.kind == "percent":
            discount = _quantize_cents(Decimal(remaining) * Decimal(coupon.value) / Decimal("100"))
        else:
            discount = coupon.value
        if coupon.max_discount_cents is not None:
            discount = min(discount, coupon.max_discount_cents)
        discount = min(discount, remaining)
        total_discount += discount
        remaining -= discount
        applied.append(coupon.code)
    return total_discount, applied


def calculate_order_total(
    items: list[OrderItem],
    *,
    coupons: list[Coupon] | None = None,
    is_vip: bool = False,
    region: str = "CN",
) -> dict:
    if not items:
        raise PricingError("Order must contain at least one item")
    if region not in ALLOWED_TAX_REGIONS:
        raise PricingError(f"Unsupported tax region: {region}")

    subtotal = 0
    total_qty = 0
    for item in items:
        validate_item(item)
        subtotal += item.unit_price_cents * item.quantity
        total_qty += item.quantity

    bulk_rate = bulk_discount_rate(total_qty, is_vip)
    bulk_discount = _quantize_cents(Decimal(subtotal) * bulk_rate)
    after_bulk = subtotal - bulk_discount

    coupon_discount, applied_codes = apply_coupons(after_bulk, coupons or [], is_vip=is_vip)
    taxable = max(0, after_bulk - coupon_discount)

    tax_rate = ALLOWED_TAX_REGIONS[region]
    tax_cents = _quantize_cents(Decimal(taxable) * tax_rate)
    shipping_cents = 0 if (is_vip or taxable >= 10_000) else 1_200
    grand_total = taxable + tax_cents + shipping_cents

    return {
        "subtotal_cents": subtotal,
        "bulk_discount_cents": bulk_discount,
        "coupon_discount_cents": coupon_discount,
        "applied_coupons": applied_codes,
        "taxable_cents": taxable,
        "tax_cents": tax_cents,
        "shipping_cents": shipping_cents,
        "grand_total_cents": grand_total,
    }


def transition_order_state(
    current: str,
    target: str,
    *,
    payment_verified: bool = False,
    shipped_with_tracking: bool = False,
) -> dict:
    if current not in VALID_TRANSITIONS:
        raise InvalidTransitionError(f"Unknown current state: {current}")
    if target not in VALID_TRANSITIONS:
        raise InvalidTransitionError(f"Unknown target state: {target}")
    if current == target:
        if current in ("cancelled", "refunded"):
            return {"status": current, "code": f"already_{current}"}
        raise InvalidTransitionError(f"No-op transition not allowed for {current}")
    if target not in VALID_TRANSITIONS[current]:
        raise InvalidTransitionError(f"Transition {current} -> {target} is not allowed")
    if target == "confirmed" and not payment_verified:
        raise InvalidTransitionError("Cannot confirm order without verified payment")
    if target == "shipped" and not shipped_with_tracking:
        raise InvalidTransitionError("Cannot ship order without tracking number")
    return {"status": target, "code": f"transitioned_to_{target}"}


def calculate_refund(
    paid_cents: int,
    already_refunded_cents: int,
    requested_cents: int,
    *,
    order_status: str,
    days_since_delivery: int = 0,
) -> dict:
    if type(paid_cents) is not int or paid_cents <= 0:
        raise PricingError("paid_cents must be a positive integer")
    if type(already_refunded_cents) is not int or already_refunded_cents < 0:
        raise PricingError("already_refunded_cents must be a non-negative integer")
    if type(requested_cents) is not int or requested_cents <= 0:
        raise PricingError("requested_cents must be a positive integer")
    if order_status not in ("confirmed", "shipped", "delivered"):
        raise InvalidTransitionError(f"Refund not allowed in status {order_status}")
    if order_status == "delivered" and days_since_delivery > 30:
        raise InvalidTransitionError("Refund window expired after 30 days")
    remaining = paid_cents - already_refunded_cents
    if remaining <= 0:
        raise PricingError("Order is already fully refunded")
    if requested_cents > remaining:
        raise PricingError("Requested refund exceeds remaining refundable balance")

    restocking_fee = 0
    if order_status == "delivered" and days_since_delivery > 7:
        restocking_fee = _quantize_cents(Decimal(requested_cents) * Decimal("0.10"))
    net_refund = requested_cents - restocking_fee
    new_refunded = already_refunded_cents + requested_cents
    return {
        "approved_cents": requested_cents,
        "restocking_fee_cents": restocking_fee,
        "net_refund_cents": net_refund,
        "remaining_refundable_cents": paid_cents - new_refunded,
        "fully_refunded": new_refunded == paid_cents,
    }
