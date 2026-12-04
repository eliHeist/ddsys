"""What a drafter returns: cost lines for staff to check. Shared by every provider."""
from typing import Literal

from pydantic import BaseModel, Field

Category = Literal["materials", "staff_time", "outsourced", "transport", "recurring", "overhead"]


class DraftCost(BaseModel):
    description: str = Field(description="What the cost is, e.g. 'A3 full colour print'")
    category: Category
    quantity: float = Field(description="How many units")
    unit: str = Field(description="page, piece, hour, month, trip ...")
    unit_cost: float = Field(description="What ONE unit costs Dakdot in UGX (not the selling price)")
    months: int = Field(description="Recurring fees only: months included in the job; 1 otherwise")
    cost_item_id: int | None = Field(description="The price-list id when the cost comes from the price list, else null")
    confidence: Literal["low", "medium", "high"] = Field(description="high when from the price list or given in the brief")
    reason: str = Field(description="One short sentence: why this cost and quantity")


class DraftEstimate(BaseModel):
    costs: list[DraftCost]
    assumptions: list[str] = Field(description="What was assumed because the brief did not say")
    questions: list[str] = Field(description="What to ask the client to make the estimate firmer")
