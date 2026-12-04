"""The pricing rules, in one place. Plain functions on numbers, so pages, services and the quotation check all
agree. Margin is profit as a share of the PRICE (a 20% margin on a 100,000 quote is 20,000 profit).

    total cost      = direct costs + overhead % + contingency %
    floor price     = total cost / (1 - minimum margin)     the lowest price allowed without an admin
    suggested price = total cost / (1 - target margin)
"""
from dataclasses import dataclass
from decimal import ROUND_UP, Decimal

ZERO = Decimal(0)
HUNDRED = Decimal(100)

LOSS, BELOW_MINIMUM, OK = "loss", "below_minimum", "ok"
STATE_LABELS = {LOSS: "No profit", BELOW_MINIMUM: "Below minimum margin", OK: "Profitable"}


def _whole(value):
    return value.quantize(Decimal("1"), rounding=ROUND_UP)


def price_for_margin(cost, margin_pct):
    """The price that leaves `margin_pct` of it as profit, rounded up to whole shillings."""
    margin = Decimal(margin_pct) / HUNDRED
    if margin >= 1:
        raise ValueError("A margin must be below 100%.")
    return _whole(cost / (1 - margin)) if cost > 0 else ZERO


def margin_pct(price, cost):
    return ((price - cost) / price * HUNDRED).quantize(Decimal("0.1")) if price > 0 else ZERO


def state(price, cost, min_margin):
    if price <= cost or price <= 0:
        return LOSS
    if price < price_for_margin(cost, min_margin):
        return BELOW_MINIMUM
    return OK


@dataclass(frozen=True)
class Summary:
    direct: Decimal
    overhead: Decimal
    contingency: Decimal
    cost: Decimal
    price: Decimal
    floor: Decimal
    suggested: Decimal
    min_margin: Decimal
    target_margin: Decimal

    @property
    def profit(self):
        return self.price - self.cost

    @property
    def margin(self):
        return margin_pct(self.price, self.cost)

    @property
    def room(self):
        """How much the price can still come down before it needs an admin (0 when already below)."""
        return max(self.price - self.floor, ZERO)

    @property
    def state(self):
        return state(self.price, self.cost, self.min_margin)

    @property
    def state_label(self):
        return STATE_LABELS[self.state]


def summarize(direct, price, *, overhead_pct, contingency_pct, target_margin_pct, min_margin_pct):
    direct = Decimal(direct)
    overhead = _whole(direct * Decimal(overhead_pct) / HUNDRED)
    contingency = _whole(direct * Decimal(contingency_pct) / HUNDRED)
    cost = direct + overhead + contingency
    return Summary(direct=direct, overhead=overhead, contingency=contingency, cost=cost, price=Decimal(price),
                   floor=price_for_margin(cost, min_margin_pct), suggested=price_for_margin(cost, target_margin_pct),
                   min_margin=Decimal(min_margin_pct), target_margin=Decimal(target_margin_pct))


def for_estimate(estimate, min_margin_pct):
    """The summary of an estimate (prefetch `costs` and `lines`)."""
    direct = sum((c.amount for c in estimate.costs.all()), ZERO)
    return summarize(direct, estimate.total, overhead_pct=estimate.overhead_pct,
                     contingency_pct=estimate.contingency_pct, target_margin_pct=estimate.target_margin_pct,
                     min_margin_pct=min_margin_pct)
