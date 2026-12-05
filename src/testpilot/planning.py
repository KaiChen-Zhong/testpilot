from testpilot.contracts import Case, Contract, TestPoint


def design_points(contract: Contract) -> list[TestPoint]:
    lower, upper = contract.min_quantity, contract.max_quantity
    return [
        TestPoint(
            id="quantity-boundaries",
            clause=contract.quantity_clause,
            technique="boundary",
            objective="Check both inclusive boundaries and their adjacent invalid values",
            operation="create_order",
            inputs=list(dict.fromkeys([lower - 1, lower, upper, upper + 1])),
        ),
        TestPoint(
            id="quantity-types",
            clause=contract.quantity_clause,
            technique="equivalence",
            objective="Check a representative valid quantity and invalid scalar types",
            operation="create_order",
            inputs=[(lower + upper) // 2, 1.5, "2", True, None],
        ),
        TestPoint(
            id="cancel-states",
            clause=contract.cancel_clause,
            technique="transition",
            objective="Check cancellation from each state and repeated cancellation",
            operation="cancel_order",
            inputs=["draft", "confirmed", "cancelled"],
        ),
    ]


def expected_create(contract: Contract, quantity) -> dict:
    if type(quantity) is not int:
        return {"status": "rejected", "code": "quantity_type"}
    if contract.min_quantity <= quantity <= contract.max_quantity:
        return {"status": "confirmed", "quantity": quantity}
    return {"status": "rejected", "code": "quantity_range"}


def expected_cancel(contract: Contract, state: str) -> dict:
    if state in contract.cancel_from:
        return {"status": "cancelled", "code": "cancelled"}
    if state == "cancelled" and contract.cancelled_is_idempotent:
        return {"status": "cancelled", "code": "already_cancelled"}
    return {"status": state, "code": "invalid_transition"}


def generate_cases(contract: Contract, points: list[TestPoint]) -> list[Case]:
    cases = []
    for point in points:
        for index, value in enumerate(point.inputs, start=1):
            expected = (
                expected_create(contract, value)
                if point.operation == "create_order"
                else expected_cancel(contract, value)
            )
            cases.append(
                Case(
                    id=f"{point.id}-{index:02d}",
                    point=point.id,
                    clause=point.clause,
                    operation=point.operation,
                    input=value,
                    expected=expected,
                )
            )
    return cases
