"""Estimates: what a job costs, what to charge, approval, and the quotation it becomes.

The rules (pricing.calc): an estimate is never approved at or below its cost, by anyone. Below the company's
minimum margin it needs an admin and a written reason. Its quotation is checked against the approved cost
(check_quotation_price), so editing the quote later cannot slip under it either.
"""
from decimal import ROUND_DOWN, ROUND_UP, Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.billing.services.common import assert_project_matches, write_lines
from apps.core.async_utils import service
from apps.core.models import CompanySettings
from apps.core.permissions import ADMINS, EVERYONE, MONEY, require_role, role_of

from . import calc
from .models import CostCategory, CostItem, Estimate, EstimateCost, EstimateLine

Status = Estimate.Status
ONE = Decimal(1)


def _lock(estimate):
    return Estimate.objects.select_for_update().get(pk=estimate.pk)


def _assert_draft(estimate):
    if not estimate.is_draft:
        raise ValidationError(f"{estimate.label} is {estimate.get_status_display().lower()}: reopen it to change it.")


def _pct(value, name):
    try:
        value = Decimal(value)
    except (InvalidOperation, TypeError):
        raise ValidationError(f"{name} must be a number.")
    if not 0 <= value < 100:
        raise ValidationError(f"{name} must be from 0 to just under 100.")
    return value


def summary(estimate):
    """The live numbers of an estimate against today's minimum margin."""
    return calc.for_estimate(estimate, CompanySettings.load().min_margin_pct)


def clean_cost(spec):
    description = (spec.get("description") or "").strip()
    if not description:
        raise ValidationError("Every cost needs a description.")
    try:
        quantity = Decimal(spec.get("quantity") or 1)
        unit_cost = Decimal(spec.get("unit_cost") or 0)
        months = int(spec.get("months") or 1)
    except (InvalidOperation, ValueError, TypeError):
        raise ValidationError(f'"{description}": quantity, cost and months must be numbers.')
    if quantity <= 0:
        raise ValidationError(f'"{description}": the quantity must be more than 0.')
    if unit_cost < 0:
        raise ValidationError(f'"{description}": the cost cannot be negative.')
    if not 1 <= months <= 120:
        raise ValidationError(f'"{description}": months must be from 1 to 120.')
    category = spec.get("category") if spec.get("category") in CostCategory.values else CostCategory.OVERHEAD
    source = spec.get("source") if spec.get("source") in EstimateCost.Source.values else EstimateCost.Source.MANUAL
    return {"description": description[:255], "category": category, "quantity": quantity,
            "unit": (spec.get("unit") or "").strip()[:30], "unit_cost": unit_cost, "months": months,
            "cost_item_id": spec.get("cost_item_id") or None, "source": source,
            "ai_confidence": (spec.get("ai_confidence") or "")[:10], "ai_note": (spec.get("ai_note") or "")[:255]}


def _write_costs(estimate, specs, *, append=False):
    cleaned = [clean_cost(spec) for spec in specs]
    start = 0
    if append:
        start = estimate.costs.count()
    else:
        estimate.costs.all().delete()
    EstimateCost.objects.bulk_create(
        EstimateCost(estimate=estimate, sort_order=start + i, **spec) for i, spec in enumerate(cleaned))


def _write_selling(estimate, lines):
    if lines:
        write_lines(estimate, EstimateLine, "estimate", lines)
    else:
        estimate.lines.all().delete()


@service
@transaction.atomic
def create_estimate(by, *, client, title, project=None, brief="", costs=(), lines=(), overhead_pct=None,
                    contingency_pct=0, target_margin_pct=None):
    """A new draft estimate. Anyone may cost a job; approving it needs a finance role."""
    require_role(by, *EVERYONE)
    assert_project_matches(client, project)
    if not (title or "").strip():
        raise ValidationError("Give the estimate a title.")
    settings = CompanySettings.load()
    estimate = Estimate.objects.create(
        client=client, project=project, title=title.strip(), brief=brief, created_by=by,
        overhead_pct=_pct(settings.default_overhead_pct if overhead_pct is None else overhead_pct, "Overhead"),
        contingency_pct=_pct(contingency_pct or 0, "Contingency"),
        target_margin_pct=_pct(settings.default_target_margin_pct if target_margin_pct is None else target_margin_pct,
                               "Target margin"),
    )
    _write_costs(estimate, costs)
    _write_selling(estimate, lines)
    return estimate


@service
@transaction.atomic
def update_estimate(estimate, by, *, client, title, project=None, brief="", costs=(), lines=(), overhead_pct=0,
                    contingency_pct=0, target_margin_pct=0):
    require_role(by, *EVERYONE)
    estimate = _lock(estimate)
    _assert_draft(estimate)
    assert_project_matches(client, project)
    if not (title or "").strip():
        raise ValidationError("Give the estimate a title.")
    estimate.client, estimate.project, estimate.title, estimate.brief = client, project, title.strip(), brief
    estimate.overhead_pct = _pct(overhead_pct, "Overhead")
    estimate.contingency_pct = _pct(contingency_pct, "Contingency")
    estimate.target_margin_pct = _pct(target_margin_pct, "Target margin")
    estimate.save()
    _write_costs(estimate, costs)
    _write_selling(estimate, lines)
    return estimate


@service
@transaction.atomic
def delete_draft(estimate, by):
    require_role(by, *EVERYONE)
    estimate = _lock(estimate)
    _assert_draft(estimate)
    estimate.delete()


@service
@transaction.atomic
def fill_prices(estimate, by, *, mode="each"):
    """Selling lines from the costs at the target margin: one line per cost (`each`), or a single fixed-amount
    line named after the estimate (`single`). Staff can rename and merge them afterwards."""
    require_role(by, *EVERYONE)
    estimate = _lock(estimate)
    _assert_draft(estimate)
    costs = list(estimate.costs.select_related("cost_item"))
    if not costs:
        raise ValidationError("Add the costs first: the prices are worked out from them.")
    numbers = summary(estimate)
    if numbers.direct <= 0:
        raise ValidationError("The costs come to 0: there is nothing to mark up.")
    if mode == "single":
        lines = [{"description": estimate.title, "unit_price": numbers.suggested, "is_lump_sum": True}]
    else:
        factor = numbers.suggested / numbers.direct  # covers overhead, contingency and the target margin
        lines = []
        for c in costs:
            if c.amount <= 0:
                continue
            listed = c.cost_item.sell_price if c.cost_item_id and c.cost_item and c.cost_item.sell_price else None
            lines.append({"description": c.description, "quantity": c.quantity * c.months,
                          # our list selling price where there is one, else marked up to the target
                          "unit_price": listed or (c.unit_cost * factor).quantize(ONE, rounding=ROUND_UP),
                          "note": f"{c.months} months" if c.months > 1 else ""})
    write_lines(estimate, EstimateLine, "estimate", lines)
    return estimate


@service
@transaction.atomic
def set_price(estimate, by, *, total):
    """Bring the selling total to `total` (to meet a client's budget), scaling every line. Never at or below cost;
    below the minimum margin it is allowed on a draft, but then only an admin can approve it."""
    require_role(by, *EVERYONE)
    estimate = _lock(estimate)
    _assert_draft(estimate)
    total = Decimal(total)
    lines = list(estimate.lines.all())
    if not lines or estimate.total <= 0:
        raise ValidationError("Add selling lines first (or fill them from the costs).")
    numbers = summary(estimate)
    if total <= numbers.cost:
        raise ValidationError(f"{total:,.0f} is not above the cost of {numbers.cost:,.0f}: the job would make no profit.")
    factor = total / estimate.total
    for line in lines:
        line.unit_price = (line.unit_price * factor).quantize(ONE, rounding=ROUND_DOWN)
    # whole shillings lost to rounding go on a fixed-amount or single-quantity line, if there is one
    left = total - sum(line.quantity * line.unit_price for line in lines)
    target = next((line for line in reversed(lines) if line.is_lump_sum or line.quantity == 1), None)
    if target is not None and left > 0:
        target.unit_price += left
    EstimateLine.objects.bulk_update(lines, ["unit_price"])
    return summary(estimate)


@service
@transaction.atomic
def approve_estimate(estimate, by, *, override_reason=""):
    """Approve the price. At or below cost: refused, whoever asks. Below the minimum margin: only an admin, with a
    written reason that stays on the estimate. The cost and price are frozen for its quotation's checks."""
    require_role(by, *MONEY)
    estimate = _lock(estimate)
    _assert_draft(estimate)
    if not estimate.costs.exists():
        raise ValidationError("An estimate needs its costs before it can be approved.")
    if not estimate.lines.exists():
        raise ValidationError("Add the selling lines (what the client will see) before approving.")
    min_margin = CompanySettings.load().min_margin_pct
    numbers = calc.for_estimate(estimate, min_margin)
    reason = (override_reason or "").strip()
    if numbers.state == calc.LOSS:
        raise ValidationError(f"The price ({numbers.price:,.0f}) does not cover the cost ({numbers.cost:,.0f}). "
                              "A quote that makes no profit cannot be approved.")
    if numbers.state == calc.BELOW_MINIMUM:
        if not (by.is_superuser or role_of(by) in ADMINS):
            raise ValidationError(f"The margin is {numbers.margin}%, below the {min_margin:g}% minimum. Raise the price "
                                  f"to at least {numbers.floor:,.0f}, or ask an admin to approve it.")
        if not reason:
            raise ValidationError(f"The margin is {numbers.margin}%, below the {min_margin:g}% minimum: "
                                  "say why it is approved anyway.")
    else:
        reason = ""
    estimate.status, estimate.approved_by, estimate.approved_at = Status.APPROVED, by, timezone.now()
    estimate.approved_price, estimate.approved_cost, estimate.min_margin_pct = numbers.price, numbers.cost, min_margin
    estimate.override_reason = reason
    estimate.save()
    return estimate


@service
@transaction.atomic
def reopen_estimate(estimate, by):
    """Back to a draft to change it. Its approval is cleared. Not while a live quotation stands on it."""
    require_role(by, *EVERYONE)
    estimate = _lock(estimate)
    if estimate.is_draft:
        raise ValidationError("It is already a draft.")
    live = estimate.quotations.exclude(status="void")  # pyright: ignore[reportAttributeAccessIssue]
    if live.exclude(status="draft").exists():
        raise ValidationError("Its quotation has been issued. Void the quotation first, then reopen the estimate.")
    live.filter(status="draft").delete()  # an unsent draft quotation is remade from the estimate
    estimate.status, estimate.approved_by, estimate.approved_at = Status.DRAFT, None, None
    estimate.approved_price = estimate.approved_cost = estimate.min_margin_pct = None
    estimate.override_reason = ""
    estimate.save()
    return estimate


@service
@transaction.atomic
def reject_estimate(estimate, by):
    """The client said no, or the job is off. Kept for the record."""
    require_role(by, *EVERYONE)
    estimate = _lock(estimate)
    if estimate.status not in (Status.DRAFT, Status.APPROVED):
        raise ValidationError(f"{estimate.label} is {estimate.get_status_display().lower()}.")
    estimate.status = Status.REJECTED
    estimate.save(update_fields=["status", "updated_at"])
    return estimate


@service
@transaction.atomic
def make_quotation(estimate, by):
    """A draft quotation from an approved estimate: its client, project and selling lines. The quotation is then
    edited and issued as usual, but never below what the estimate allows (check_quotation_price)."""
    from apps.billing.services.quotations import create_quotation
    require_role(by, *EVERYONE)
    estimate = _lock(estimate)
    if estimate.status == Status.QUOTED and estimate.quotations.exclude(status="void").exists():  # pyright: ignore[reportAttributeAccessIssue]
        raise ValidationError(f"{estimate.label} already has a quotation. Void it first to make another.")
    if estimate.status not in (Status.APPROVED, Status.QUOTED):
        raise ValidationError("Approve the estimate first.")
    lines = [{"description": l.description, "note": l.note, "quantity": l.quantity, "unit_price": l.unit_price,
              "is_lump_sum": l.is_lump_sum} for l in estimate.lines.all()]
    quotation = create_quotation.sync(by, client=estimate.client, project=estimate.project, lines=lines,
                                      notes=estimate.title)
    quotation.estimate = estimate
    quotation.save(update_fields=["estimate", "updated_at"])
    estimate.status = Status.QUOTED
    estimate.save(update_fields=["status", "updated_at"])
    return quotation


def check_quotation_price(quotation):
    """Refuse a costed quotation that would make no profit, or that went under the minimum margin without an
    admin's approval of that price. Called by billing.services.quotations when a draft is saved or issued."""
    if not quotation.estimate_id:
        return
    estimate = quotation.estimate
    if estimate.approved_cost is None:
        raise ValidationError(f"{estimate.label} is no longer approved: approve it again before quoting from it.")
    total, cost = quotation.total, estimate.approved_cost
    if total <= cost:
        raise ValidationError(f"This quotation ({total:,.0f}) would not cover the job's cost ({cost:,.0f}) from "
                              f"{estimate.label}. A quote that makes no profit is not allowed.")
    floor = calc.price_for_margin(cost, estimate.min_margin_pct or 0)
    if total < floor and not (estimate.is_override and total >= estimate.approved_price):
        raise ValidationError(f"This quotation ({total:,.0f}) is below the {estimate.min_margin_pct:g}% minimum margin "
                              f"(at least {floor:,.0f}). To go lower, reopen {estimate.label}, change the price there "
                              "and have an admin approve it.")


def active_price_list():
    return list(CostItem.objects.filter(is_active=True))


def _examples(limit=6):
    """Costed jobs Dakdot approved before, as one line each, for the AI's sense of scale. No client details."""
    rows = []
    estimates = (Estimate.objects.filter(status__in=(Status.APPROVED, Status.QUOTED))
                 .prefetch_related("costs").order_by("-approved_at")[:limit])
    for estimate in estimates:
        costs = "; ".join(f"{c.description} {c.quantity:g} {c.unit} x {c.unit_cost:.0f}" for c in estimate.costs.all())
        rows.append(f"{estimate.title}: {costs}")
    return rows


@service
def draft_with_ai(estimate, by, *, brief, drafter=None):
    """Ask the AI to suggest the costs of a draft estimate from `brief`, and add them to it. Only the brief, the
    price list and past jobs' cost lines are sent. Costs it matched to the price list take the price list's own
    cost and unit; the others are marked as AI suggestions with its reason, for staff to check. Returns the
    number of costs added. The AI call runs outside the database transaction (it can take a minute)."""
    from .ai.base import get_drafter
    require_role(by, *EVERYONE)
    if not (brief or "").strip():
        raise ValidationError("Describe the job first: what, how many, sizes, by when.")
    drafter = drafter or get_drafter()
    if drafter is None:
        raise ValidationError("No AI is set up. Add ANTHROPIC_API_KEY (or OPENAI_API_KEY) to the settings.")
    if not Estimate.objects.filter(pk=estimate.pk, status=Status.DRAFT).exists():
        raise ValidationError("Only a draft estimate can be drafted with AI.")
    price_list = {item.pk: item for item in active_price_list()}
    draft = drafter.draft(brief, list(price_list.values()), _examples())

    specs = []
    for cost in draft.costs:
        item = price_list.get(cost.cost_item_id) if cost.cost_item_id else None
        spec = {"description": cost.description, "category": cost.category, "quantity": max(cost.quantity, 0.01),
                "unit": cost.unit, "unit_cost": max(cost.unit_cost, 0), "months": max(cost.months, 1),
                "ai_confidence": cost.confidence, "ai_note": cost.reason, "source": EstimateCost.Source.AI}
        if item is not None:  # the price list is the truth for its own items
            spec |= {"cost_item_id": item.pk, "unit_cost": item.unit_cost, "unit": item.unit, "category": item.category,
                     "source": EstimateCost.Source.PRICE_LIST}
        specs.append({k: str(v) if isinstance(v, float) else v for k, v in spec.items()})
    notes = [f"Assumed: {a}" for a in draft.assumptions] + [f"Ask the client: {q}" for q in draft.questions]

    with transaction.atomic():
        estimate = _lock(estimate)
        _assert_draft(estimate)
        _write_costs(estimate, specs, append=True)
        estimate.brief, estimate.source = brief, Estimate.Source.AI
        estimate.ai_assumptions = "\n".join(notes)
        estimate.save(update_fields=["brief", "source", "ai_assumptions", "updated_at"])
    return len(specs)
