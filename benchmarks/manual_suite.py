"""Handwritten representative order regression cases."""

from testpilot.order_rules import cancel_order, create_order


def test_regular_order():
    assert create_order(3) == {"status": "confirmed", "quantity": 3}


def test_high_quantity_rejected():
    assert create_order(20) == {"status": "rejected", "code": "quantity_range"}


def test_text_quantity_rejected():
    assert create_order("2") == {"status": "rejected", "code": "quantity_type"}


def test_confirmed_order_can_be_cancelled():
    assert cancel_order("confirmed") == {"status": "cancelled", "code": "cancelled"}


def test_draft_order_cannot_be_cancelled():
    assert cancel_order("draft") == {"status": "draft", "code": "invalid_transition"}
