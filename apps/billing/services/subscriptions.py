"""Subscriptions: a client billed every period for a product plan or a service (hosting, a retainer).

`bill_due_subscriptions` runs every day (manage.py bill_subscriptions, from cron or the server's scheduler) and
makes the invoices that have fallen due; staff can also invoice one straight away from its page.
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.billing.models import Invoice, InvoiceInstallment, InvoiceLine, ProductPlan, Subscription, SubscriptionLine
from apps.core.async_utils import service
from apps.core.dates import add_months, period_end
from apps.core.models import CompanySettings
from apps.core.permissions import MONEY, require_role

from .common import assert_project_matches, clone_lines, copy_lines, copy_lines_times, days_from, write_lines
from .invoices import issue, split

Status = Subscription.Status
MAX_CATCH_UP = 12  # periods billed in one run for a subscription that fell far behind
MAX_AHEAD = 24  # periods one invoice may cover when a client pays ahead


def _lock(subscription):
    return Subscription.objects.select_for_update().select_related("client").get(pk=subscription.pk)


def _check(client, project, start_date, end_date):
    assert_project_matches(client, project)
    if project is not None and project.is_internal:
        raise ValidationError("Internal projects don't take subscriptions. Link a product or a client project.")
    if end_date and end_date < start_date:
        raise ValidationError("The end date is before the start date.")


def check_installments(installments, months):
    """Installments split a period into equal whole months: 12 months into 1, 2, 3, 4, 6 or 12 parts."""
    if installments >= 1 and months % installments == 0:
        return
    if months == 1:
        raise ValidationError("A one-month invoice is paid in one go: choose 1 installment.")
    choices = ", ".join(str(n) for n in range(1, months + 1) if months % n == 0)
    raise ValidationError(f"{months} months split into {choices} installments.")


def _fresh(plan):
    return ProductPlan.objects.select_related("product").get(pk=plan.pk) if plan is not None else None


def _plan_terms(plan, project, title):
    """What a plan decides for its subscription: the product, the interval, a default title."""
    if project is not None and project.pk != plan.product_id:
        raise ValidationError(f"The {plan.name} plan is for {plan.product.title}, not {project.title}.")
    return plan.product, plan.interval_months, (title or "").strip() or f"{plan.product.title} - {plan.name}"


@service
@transaction.atomic
def create_subscription(by, *, client, title="", lines=(), start_date, interval_months=1, project=None, plan=None,
                        end_date=None, auto_issue=False, due_days=7, installments=1, external_ref="", notes=""):
    """Start billing a client, on one of a product's plans (its lines and interval are copied) or custom
    (`plan` None: its own `lines` and `interval_months`). The first invoice is made on `start_date`."""
    require_role(by, *MONEY)
    plan = _fresh(plan)
    if plan is not None:
        if not plan.is_active:
            raise ValidationError(f"The {plan.name} plan is no longer offered.")
        project, interval_months, title = _plan_terms(plan, project, title)
    elif not (title or "").strip():
        raise ValidationError("Give the subscription a title.")
    _check(client, project, start_date, end_date)
    check_installments(installments, interval_months)
    subscription = Subscription.objects.create(
        client=client, project=project, plan=plan, title=title.strip(), start_date=start_date,
        next_invoice_date=start_date, interval_months=interval_months, end_date=end_date, auto_issue=auto_issue,
        due_days=due_days, installments=installments, external_ref=external_ref.strip(), notes=notes, created_by=by,
    )
    if plan is not None:
        clone_lines(plan, SubscriptionLine, "subscription", subscription)
    else:
        write_lines(subscription, SubscriptionLine, "subscription", lines)
    return subscription


@service
@transaction.atomic
def update_subscription(subscription, by, *, client, title="", lines=(), start_date, interval_months=1, project=None,
                        plan=None, end_date=None, auto_issue=False, due_days=7, installments=1, external_ref="",
                        notes=""):
    """Change the subscription. Invoices already made keep their lines; the next one uses the new ones.
    Staying on the same plan keeps the subscriber's price; moving to another plan takes that plan's price;
    going custom takes the posted lines. The start date only moves the next invoice date while nothing has
    been invoiced yet."""
    require_role(by, *MONEY)
    subscription = _lock(subscription)
    if subscription.status == Status.ENDED:
        raise ValidationError("This subscription has ended. Start a new one instead.")
    plan = _fresh(plan)
    plan_changed = (plan.pk if plan else None) != subscription.plan_id
    if plan is not None:
        if plan_changed and not plan.is_active:
            raise ValidationError(f"The {plan.name} plan is no longer offered.")
        project, interval_months, title = _plan_terms(plan, project, title)
        if not plan_changed:
            interval_months = subscription.interval_months  # pushed to it with the plan's price, if at all
    elif not (title or "").strip():
        raise ValidationError("Give the subscription a title.")
    _check(client, project, start_date, end_date)
    check_installments(installments, interval_months)
    has_invoices = subscription.invoices.exists()
    if has_invoices and client.pk != subscription.client_id:
        raise ValidationError("This subscription has invoices, so its client cannot change.")
    if not has_invoices:
        subscription.start_date = subscription.next_invoice_date = start_date
    subscription.client, subscription.project, subscription.plan, subscription.title = client, project, plan, title.strip()
    subscription.interval_months, subscription.end_date, subscription.auto_issue = interval_months, end_date, auto_issue
    subscription.due_days, subscription.installments = due_days, installments
    subscription.external_ref, subscription.notes = external_ref.strip(), notes
    subscription.save()
    if plan is None:
        write_lines(subscription, SubscriptionLine, "subscription", lines)
    elif plan_changed:
        SubscriptionLine.objects.filter(subscription=subscription).delete()
        clone_lines(plan, SubscriptionLine, "subscription", subscription)
    return subscription


@service
@transaction.atomic
def set_status(subscription, by, *, status):
    """Pause (no invoices until resumed), resume, or end for good."""
    require_role(by, *MONEY)
    subscription = _lock(subscription)
    if subscription.status == Status.ENDED:
        raise ValidationError("This subscription has ended and cannot change.")
    if status not in Status.values or status == subscription.status:
        raise ValidationError("Nothing to change.")
    if status == Status.ACTIVE and subscription.next_invoice_date < timezone.localdate():
        # resuming after a pause: start again from today rather than billing the paused months
        subscription.next_invoice_date = timezone.localdate()
    subscription.status = status
    subscription.save(update_fields=["status", "next_invoice_date", "updated_at"])
    return subscription


def make_invoice(subscription, periods=1, installments=None):
    """The invoice for the subscription's next `periods` periods (locked row expected), then move the next date
    on past them. One period is the usual bill; more is a client paying ahead for longer. `installments` (the
    subscription's own setting for a single period) splits it into parts due through the time it covers.
    Issued straight away when `auto_issue` is on; otherwise left as a draft to check and issue."""
    if subscription.status != Status.ACTIVE:
        raise ValidationError(f"The subscription is {subscription.get_status_display().lower()}.")
    if not 1 <= periods <= MAX_AHEAD:
        raise ValidationError(f"Bill between 1 and {MAX_AHEAD} periods at once.")
    months = subscription.interval_months * periods
    installments = subscription.installments if installments is None else installments
    check_installments(installments, months)
    start = subscription.next_invoice_date
    end = period_end(start, months)
    if subscription.end_date and start > subscription.end_date:
        raise ValidationError("The subscription's end date has passed.")
    if not subscription.lines.exists():
        raise ValidationError("The subscription has no lines to invoice.")
    span = f"{periods} periods, " if periods > 1 else ""
    notes = f"{subscription.title}: {span}{start:%d/%m/%Y} to {end:%d/%m/%Y}."
    if installments > 1:
        notes += f" Payable in {installments} installments (see the schedule)."
    invoice = Invoice.objects.create(
        client=subscription.client, project=subscription.project, subscription=subscription, period_start=start,
        period_end=end, currency=subscription.currency, notes=f"{notes}\n{subscription.notes}".strip(),
        terms=CompanySettings.load().invoice_terms, created_by=subscription.created_by,
        due_date=days_from(start, subscription.due_days),
    )
    if periods > 1:
        copy_lines_times(subscription, InvoiceLine, "invoice", invoice, periods)
    else:
        copy_lines(subscription, InvoiceLine, "invoice", invoice)
    if installments > 1:
        step = months // installments
        InvoiceInstallment.objects.bulk_create(
            InvoiceInstallment(invoice=invoice, amount=amount, due_date=days_from(add_months(start, i * step), subscription.due_days))
            for i, amount in enumerate(split(invoice.total, installments)))
    if subscription.auto_issue:
        invoice.due_date = days_from(timezone.localdate(), subscription.due_days)
        issue(invoice)
    subscription.next_invoice_date = add_months(start, months)
    if subscription.end_date and subscription.next_invoice_date > subscription.end_date:
        subscription.status = Status.ENDED
    subscription.save(update_fields=["next_invoice_date", "status", "updated_at"])
    return invoice


@service
@transaction.atomic
def invoice_now(subscription, by):
    """Make the next period's invoice today instead of waiting for its date."""
    require_role(by, *MONEY)
    return make_invoice(_lock(subscription))


@service
@transaction.atomic
def invoice_ahead(subscription, by, *, periods, installments=1):
    """A client paying for longer than one period: one invoice for the next `periods` periods, paid at once or
    in `installments`. The subscription then bills again after the time it covers."""
    require_role(by, *MONEY)
    return make_invoice(_lock(subscription), periods=periods, installments=installments)


def bill_due_subscriptions(on_date=None):
    """Invoice every active subscription whose next date has come, catching up missed periods. One transaction per
    subscription, so one bad subscription doesn't stop the rest. Returns (invoices made, errors)."""
    on_date = on_date or timezone.localdate()
    made, errors = [], []
    due = Subscription.objects.filter(status=Status.ACTIVE, next_invoice_date__lte=on_date).values_list("pk", flat=True)
    for pk in list(due):
        for _ in range(MAX_CATCH_UP):
            try:
                with transaction.atomic():
                    subscription = Subscription.objects.select_for_update().select_related("client").get(pk=pk)
                    if subscription.status != Status.ACTIVE or subscription.next_invoice_date > on_date:
                        break
                    made.append(make_invoice(subscription))
            except ValidationError as error:
                errors.append((pk, "; ".join(error.messages)))
                break
    return made, errors

