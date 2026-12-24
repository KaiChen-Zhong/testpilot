"""Realistic engineer-written baseline test suite for pricing_engine.py."""

from decimal import Decimal

import pytest

from testpilot.pricing_engine import (
    Coupon,
    InvalidTransitionError,
    OrderItem,
    PricingError,
    apply_coupons,
    bulk_discount_rate,
    calculate_order_total,
    calculate_refund,
    transition_order_state,
    validate_item,
)


def test_validate_item_happy_and_empty_sku():
    validate_item(OrderItem(sku="BOOK-1", unit_price_cents=1500, quantity=2))
    with pytest.raises(PricingError):
        validate_item(OrderItem(sku="", unit_price_cents=1500, quantity=1))
    with pytest.raises(PricingError):
        validate_item(OrderItem(sku="BOOK-1", unit_price_cents=0, quantity=1))


def test_bulk_discount_tiers():
    assert bulk_discount_rate(2, False) == Decimal("0.00")
    assert bulk_discount_rate(5, False) == Decimal("0.05")
    assert bulk_discount_rate(12, False) == Decimal("0.10")
    assert bulk_discount_rate(25, True) == Decimal("0.20")


def test_apply_coupons_percent_and_fixed():
    c1 = Coupon(code="SAVE10", kind="percent", value=10)
    assert apply_coupons(5000, [c1]) == (500, ["SAVE10"])
    c2 = Coupon(code="FLAT300", kind="fixed", value=300)
    assert apply_coupons(5000, [c2]) == (300, ["FLAT300"])
    with pytest.raises(PricingError):
        apply_coupons(5000, [c1, c1])


def test_calculate_order_total_cn_and_vip_shipping():
    items = [OrderItem(sku="A", unit_price_cents=3000, quantity=2)]
    res = calculate_order_total(items, region="CN")
    assert res["subtotal_cents"] == 6000
    assert res["shipping_cents"] == 1200
    assert res["tax_cents"] == 360
    assert res["grand_total_cents"] == 7560

    vip = calculate_order_total(items, is_vip=True, region="US")
    assert vip["shipping_cents"] == 0
    assert vip["bulk_discount_cents"] == 300


def test_calculate_order_total_errors():
    with pytest.raises(PricingError):
        calculate_order_total([])
    with pytest.raises(PricingError):
        calculate_order_total([OrderItem(sku="A", unit_price_cents=1000, quantity=1)], region="JP")


def test_order_state_transitions():
    assert transition_order_state("draft", "pending_payment")["status"] == "pending_payment"
    assert (
        transition_order_state("pending_payment", "confirmed", payment_verified=True)["status"]
        == "confirmed"
    )
    assert (
        transition_order_state("confirmed", "shipped", shipped_with_tracking=True)["status"]
        == "shipped"
    )
    assert transition_order_state("cancelled", "cancelled")["code"] == "already_cancelled"
    with pytest.raises(InvalidTransitionError):
        transition_order_state("draft", "delivered")
    with pytest.raises(InvalidTransitionError):
        transition_order_state("confirmed", "shipped", shipped_with_tracking=False)


def test_calculate_refund_normal_and_errors():
    res = calculate_refund(5000, 0, 2000, order_status="confirmed")
    assert res["net_refund_cents"] == 2000
    assert res["remaining_refundable_cents"] == 3000
    assert res["fully_refunded"] is False

    late = calculate_refund(5000, 0, 5000, order_status="delivered", days_since_delivery=10)
    assert late["restocking_fee_cents"] == 500
    assert late["net_refund_cents"] == 4500
    assert late["fully_refunded"] is True

    with pytest.raises(InvalidTransitionError):
        calculate_refund(5000, 0, 1000, order_status="draft")
    with pytest.raises(PricingError):
        calculate_refund(5000, 4000, 2000, order_status="confirmed")
