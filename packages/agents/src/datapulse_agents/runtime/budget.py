"""Limits and measured usage for one agent investigation."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from datapulse_core.errors import ConflictError
from datapulse_core.settings import PositiveInt, Settings

NonnegativeCost = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
type BudgetLimit = Literal["max_steps", "max_tokens", "max_cost_usd"]


@dataclass(frozen=True, slots=True)
class BudgetUsage:
    steps: int
    tokens: int
    cost_usd: Decimal


@dataclass(frozen=True, slots=True)
class BudgetViolation:
    limit: BudgetLimit
    used: int | Decimal
    maximum: int | Decimal

    def details(self) -> dict[str, JsonValue]:
        return {
            "limit": self.limit,
            "used": str(self.used) if isinstance(self.used, Decimal) else self.used,
            "maximum": str(self.maximum) if isinstance(self.maximum, Decimal) else self.maximum,
        }


class BudgetLimits(BaseModel):
    """Validated caps for recorded steps, input plus output tokens, and spending."""

    model_config = ConfigDict(frozen=True)

    max_steps: PositiveInt
    max_tokens: PositiveInt
    max_cost_usd: NonnegativeCost

    @classmethod
    def from_settings(cls, settings: Settings) -> "BudgetLimits":
        return cls(
            max_steps=settings.agent_max_steps,
            max_tokens=settings.agent_max_tokens,
            max_cost_usd=Decimal(str(settings.agent_max_cost_usd)),
        )

    def check(self, usage: BudgetUsage, *, before_step: bool = False) -> BudgetViolation | None:
        """Allow a result at the exact limit and deny an additional step."""
        limits: tuple[tuple[BudgetLimit, int | Decimal, int | Decimal], ...] = (
            ("max_steps", usage.steps, self.max_steps),
            ("max_tokens", usage.tokens, self.max_tokens),
            ("max_cost_usd", usage.cost_usd, self.max_cost_usd),
        )
        for name, used, maximum in limits:
            if used > maximum or (before_step and used == maximum):
                return BudgetViolation(name, used, maximum)
        return None


class BudgetExceededError(ConflictError):
    """The run stopped and its recorded progress is available for review."""

    code = "budget_exceeded"

    def __init__(self, run_id: UUID, details: dict[str, JsonValue]) -> None:
        super().__init__(
            "agent run budget exhausted", context={"agent_run_id": str(run_id), **details}
        )
