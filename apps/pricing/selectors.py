from decimal import Decimal

from django.db.models import Q, Sum

from apps.core.models import CompanySettings
from apps.finance.models import Expense

from . import calc
from .models import CostCategory, CostItem, Estimate

ZERO = Decimal(0)
FILTERS = {"draft": (Estimate.Status.DRAFT,), "approved": (Estimate.Status.APPROVED,),
           "quoted": (Estimate.Status.QUOTED,), "rejected": (Estimate.Status.REJECTED,)}


def estimates_for(status="", query=""):
    estimates = Estimate.objects.select_related("client", "project").prefetch_related("costs", "lines")
    if status in FILTERS:
        estimates = estimates.filter(status__in=FILTERS[status])
    if query:
        estimates = estimates.filter(Q(number__icontains=query) | Q(title__icontains=query)
                                     | Q(client__name__icontains=query) | Q(brief__icontains=query))
    return estimates


async def with_numbers(estimates):
    """Attach `.numbers` (pricing.calc.Summary) to each estimate (costs and lines prefetched)."""
    min_margin = (await CompanySettings.aload()).min_margin_pct
    for estimate in estimates:
        estimate.numbers = calc.for_estimate(estimate, estimate.min_margin_pct or min_margin)
    return estimates


async def estimate_detail(pk):
    estimate = await (Estimate.objects.select_related("client", "project", "approved_by", "created_by")
                      .prefetch_related("costs", "lines", "quotations").aget(pk=pk))
    await with_numbers([estimate])
    return estimate


def price_list(include_retired=False):
    items = CostItem.objects.select_related("updated_by")
    return items if include_retired else items.filter(is_active=True)


async def estimate_vs_actual(project, money):
    """What the project's quoted estimates expected against what happened: costs, price and profit, overall
    and per cost type (expenses count by their category's "counts as"). `money` is projects.selectors.money_summary."""
    estimates = [e async for e in Estimate.objects.filter(project=project, status=Estimate.Status.QUOTED)
                 .prefetch_related("costs", "lines", "quotations")]
    if not estimates:
        return None
    est_cost = sum((e.approved_cost or ZERO for e in estimates), ZERO)
    quoted = sum((q.total for e in estimates for q in e.quotations.all() if q.status != "void"), ZERO)
    by_type = {}
    for e in estimates:
        direct = sum((c.amount for c in e.costs.all()), ZERO)
        scale = (e.approved_cost / direct) if direct and e.approved_cost else 1  # spread overhead over the types
        for c in e.costs.all():
            by_type.setdefault(c.get_category_display(), [ZERO, ZERO])[0] += (c.amount * scale).quantize(Decimal("1"))
    spent = Expense.objects.filter(project=project, status=Expense.Status.VALID)
    async for row in spent.values("category__cost_category").annotate(s=Sum("amount"), f=Sum("fee")):
        label = dict(CostCategory.choices).get(row["category__cost_category"] or "", "Not matched to a type")
        by_type.setdefault(label, [ZERO, ZERO])[1] += (row["s"] or ZERO) + (row["f"] or ZERO)
    est_profit, actual_profit = quoted - est_cost, money["invoiced"] - money["spent"]
    return {
        "estimates": estimates, "est_cost": est_cost, "quoted": quoted, "est_profit": est_profit,
        "est_margin": calc.margin_pct(quoted, est_cost), "spent": money["spent"], "invoiced": money["invoiced"],
        "actual_profit": actual_profit, "actual_margin": calc.margin_pct(money["invoiced"], money["spent"]),
        "cost_left": est_cost - money["spent"], "overspent": max(money["spent"] - est_cost, ZERO),
        "numbers": ", ".join(e.number for e in estimates),
        "by_type": [(label, est, act) for label, (est, act) in sorted(by_type.items())],
    }



def costing(estimate, total):
    """A document's total against its estimate's approved cost (None when not costed or not approved)."""
    if estimate is None or estimate.approved_cost is None:
        return None
    cost = estimate.approved_cost
    min_margin = estimate.min_margin_pct or 0
    return {"estimate": estimate, "cost": cost, "profit": total - cost, "margin": calc.margin_pct(total, cost),
            "state": calc.state(total, cost, min_margin) if not (estimate.is_override and total >= (estimate.approved_price or 0))
            else calc.OK, "below_cost": total <= cost}
