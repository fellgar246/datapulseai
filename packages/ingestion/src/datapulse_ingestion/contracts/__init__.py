"""Pydantic contracts for the four ShopFlow sources."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

type ContractPolicy = Literal["warn", "quarantine"]

Country = Literal["US", "MX", "BR", "GB", "DE", "ES"]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Identifier = Annotated[int, Field(ge=0)]
Text = Annotated[str, Field(min_length=1)]


class SourceContract(BaseModel):
    """Shared timestamps for incremental ShopFlow records."""

    model_config = ConfigDict(extra="ignore", strict=False)

    created_at: AwareDatetime
    updated_at: AwareDatetime


class OrderContract(SourceContract):
    order_id: Identifier
    customer_id: Identifier
    product_id: Identifier
    quantity: Annotated[int, Field(gt=0)]
    amount: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
    currency: Currency
    country: Country
    channel: Literal["web", "mobile_app", "marketplace"]
    status: Literal["placed", "cancelled"]


class CustomerContract(SourceContract):
    customer_id: Identifier
    full_name: Text
    email: Text
    phone: Text
    country: Country
    city: Text


class ProductContract(SourceContract):
    product_id: Identifier
    sku: Text
    name: Text
    category: Literal["electronics", "home", "apparel", "beauty", "sports", "books"]
    price: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
    is_active: bool


class PaymentContract(SourceContract):
    payment_id: Text
    order_id: Identifier
    amount: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
    currency: Currency
    method: Literal["card", "paypal", "bank_transfer", "gift_card"]
    status: Literal["captured", "failed"]
