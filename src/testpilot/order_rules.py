"""Order service rules exercised by the two mutation benchmark suites."""


def create_order(quantity):
    if type(quantity) is not int:
        return {"status": "rejected", "code": "quantity_type"}
    if quantity < 1 or quantity > 10:
        return {"status": "rejected", "code": "quantity_range"}
    return {"status": "confirmed", "quantity": quantity}


def cancel_order(state):
    if state == "confirmed":
        return {"status": "cancelled", "code": "cancelled"}
    if state == "cancelled":
        return {"status": "cancelled", "code": "already_cancelled"}
    return {"status": state, "code": "invalid_transition"}
