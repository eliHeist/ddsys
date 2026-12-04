"""A product's plans: what it sells and for how much (billing.ProductPlan).

Subscriptions copy a plan's lines when they take it, so a new price reaches existing subscribers only when the
change says so (`update_subscribers`), and then from their next invoice: invoices already made never change.
"""
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.billing.models import PlanLine, ProductPlan, Subscription, SubscriptionLine
from apps.core.async_utils import service
from apps.core.permissions import MONEY, require_role

from .common import clone_lines, write_lines


def _check(product, code, plan=None):
    if not product.is_product:
        raise ValidationError(f"{product.title} is not one of our products: only products have plans.")
    taken = ProductPlan.objects.filter(product=product, code=code)
    if plan is not None:
        taken = taken.exclude(pk=plan.pk)
    if taken.exists():
        raise ValidationError(f"{product.title} already has a plan with the code “{code}”.")


@service
@transaction.atomic
def create_plan(by, *, product, name, code, interval_months, lines, description="", is_active=True):
    require_role(by, *MONEY)
    _check(product, code)
    plan = ProductPlan.objects.create(product=product, name=name.strip(), code=code, interval_months=interval_months,
                                      description=description, is_active=is_active, created_by=by)
    write_lines(plan, PlanLine, "plan", lines)
    return plan


@service
@transaction.atomic
def update_plan(plan, by, *, name, code, interval_months, lines, description="", is_active=True,
                update_subscribers=False):
    """Change a plan. Its subscribers keep their price unless `update_subscribers`: then every one that has not
    ended takes the new lines and interval from its next invoice. Returns how many subscriptions changed."""
    require_role(by, *MONEY)
    plan = ProductPlan.objects.select_for_update().select_related("product").get(pk=plan.pk)
    _check(plan.product, code, plan)
    if interval_months != plan.interval_months and not update_subscribers \
            and plan.subscriptions.exclude(status=Subscription.Status.ENDED).exists():
        raise ValidationError("Changing how often the plan is billed changes it for its subscribers too: "
                              "tick “Update current subscribers” to do that.")
    plan.name, plan.code, plan.interval_months = name.strip(), code, interval_months
    plan.description, plan.is_active = description, is_active
    plan.save()
    write_lines(plan, PlanLine, "plan", lines)
    if not update_subscribers:
        return 0
    subscribers = list(plan.subscriptions.select_for_update().exclude(status=Subscription.Status.ENDED))
    for subscription in subscribers:
        if plan.interval_months % subscription.installments:
            subscription.installments = 1
        subscription.interval_months = plan.interval_months
        subscription.save(update_fields=["interval_months", "installments", "updated_at"])
        SubscriptionLine.objects.filter(subscription=subscription).delete()
        clone_lines(plan, SubscriptionLine, "subscription", subscription)
    return len(subscribers)
