from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

OrderState = Literal["draft", "confirmed", "cancelled"]
Variant = Literal[
    "original",
    "renamed",
    "relocated",
    "restyled",
    "ambiguous",
    "missing",
    "duplicate_legacy",
    "product_bug",
    "drift_product_bug",
    "transient",
]
VARIANTS = (
    "original",
    "renamed",
    "relocated",
    "restyled",
    "ambiguous",
    "missing",
    "duplicate_legacy",
    "product_bug",
    "drift_product_bug",
    "transient",
)


class Contract(BaseModel):
    """Supported policy schema for the order demo driver."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(min_length=1, max_length=160)
    min_quantity: int = Field(ge=0, le=100_000)
    max_quantity: int = Field(ge=0, le=100_000)
    cancel_from: list[Literal["draft", "confirmed"]] = Field(min_length=1, max_length=2)
    cancelled_is_idempotent: bool
    quantity_clause: str = Field(pattern=r"^[A-Z][A-Z0-9-]{1,39}$")
    cancel_clause: str = Field(pattern=r"^[A-Z][A-Z0-9-]{1,39}$")

    @model_validator(mode="after")
    def validate_policy(self):
        if self.min_quantity > self.max_quantity:
            raise ValueError("min_quantity must be at most max_quantity")
        if self.quantity_clause == self.cancel_clause:
            raise ValueError("clause identifiers must be distinct")
        if len(set(self.cancel_from)) != len(self.cancel_from):
            raise ValueError("cancel_from must have distinct states")
        return self


class TestPoint(BaseModel):
    id: str
    clause: str
    technique: Literal["boundary", "equivalence", "transition"]
    objective: str
    operation: Literal["create_order", "cancel_order"]
    inputs: list


class Case(BaseModel):
    id: str
    point: str
    clause: str
    operation: Literal["create_order", "cancel_order"]
    input: int | float | bool | str | None
    expected: dict
