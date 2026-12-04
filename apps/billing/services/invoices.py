from decimal import ROUND_DOWN, Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.billing.models import Invoice, InvoiceInstallment, InvoiceLine
from apps.core.async_utils import service
from apps.core.models import CompanySettings
from apps.core.permissions import EVERYONE, MONEY, require_role

from .common import assert_draft, assert_project_matches, days_from, replace_lines, today
from .receipts import auto_apply, release

Status = Invoice.Status


def _lock(invoice):
    return Invoice.objects.select_for_update().get(pk=invoice.pk)


@service
@transaction.atomic
def create_invoice(by, *, client, lines, project=None, notes="", terms=None, due_date=None, installments=None):
    """Save a new draft invoice. Anyone may draft; issuing needs a finance role. `installments` (see
    set_installments) splits it into parts with their own due dates, e.g. a deposit now and the balance later."""
    require_role(by, *EVERYONE)
    assert_project_matches(client, project)
    invoice = Invoice.objects.create(
        client=client, project=project, notes=notes, due_date=due_date, created_by=by,
        terms=CompanySettings.load().invoice_terms if terms is None else terms,
    )
    replace_lines(invoice, InvoiceLine, "invoice", lines)
    if installments is not None:
        set_installments(invoice, installments)
    return invoice


@service
@transaction.atomic
def update_invoice(invoice, by, *, client, lines, project=None, notes="", terms="", due_date=None, installments=None):
    """Change a draft. `installments` None leaves its schedule as it is; an empty list removes it."""
    require_role(by, *EVERYONE)
    invoice = _lock(invoice)
    assert_draft(invoice)
    assert_project_matches(client, project)
    if invoice.quotation_id and client.pk != invoice.client_id:
        invoice.quotation = None  # now for someone else: the quotation was only where its items came from
    invoice.client, invoice.project, invoice.notes, invoice.terms, invoice.due_date = client, project, notes, terms, due_date
    invoice.save()
    replace_lines(invoice, InvoiceLine, "invoice", lines)
    if installments is not None:
        set_installments(invoice, installments)
    return invoice


def set_installments(invoice, specs):
    """Swap a draft's payment schedule. Each spec: {label, due_date, percent} or {label, due_date, amount}.
    Shares given in percent follow the total (rounding goes to the last of them); together the parts must
    come to the total exactly. Fewer than two parts means no schedule: the invoice is paid in one go."""
    InvoiceInstallment.objects.filter(invoice=invoice).delete()
    if not specs:
        return
    if len(specs) < 2:
        raise ValidationError("A payment schedule needs at least two parts, e.g. a deposit and the balance.")
    if any(not spec.get("due_date") for spec in specs):
        raise ValidationError("Give every installment a due date.")
    parts = []
    for spec in sorted(specs, key=lambda spec: spec["due_date"]):
        percent = spec.get("percent")
        if percent is not None:
            if not 0 < percent <= 100:
                raise ValidationError("A share must be more than 0% and at most 100%.")
            amount = (invoice.total * percent / 100).quantize(Decimal("1"), rounding=ROUND_DOWN)
        else:
            amount = Decimal(spec.get("amount") or 0)
        if amount <= 0:
            raise ValidationError("Every installment must be more than 0.")
        parts.append(InvoiceInstallment(invoice=invoice, label=(spec.get("label") or "").strip()[:60],
                                        due_date=spec["due_date"], amount=amount, percent=percent))
    gap = invoice.total - sum(p.amount for p in parts)
    by_percent = [p for p in parts if p.percent is not None]
    if gap and by_percent and 0 < gap < len(parts):
        by_percent[-1].amount += gap  # the whole shillings lost rounding the percentages down
        gap = 0
    if gap:
        added = sum(p.amount for p in parts)
        raise ValidationError(f"The installments come to {added:,.0f} but the invoice total is {invoice.total:,.0f}.")
    InvoiceInstallment.objects.bulk_create(parts)
    invoice.due_date = parts[0].due_date
    invoice.save(update_fields=["due_date", "updated_at"])


def issue(invoice, by=None):
    """Date a locked draft today, number it and freeze it, then apply any deposit made for its quotation or project.
    No permission check: for services that already did one (issue_invoice) or that run unattended (subscriptions)."""
    assert_draft(invoice)
    if not invoice.lines.exists() or invoice.total <= 0:
        raise ValidationError("An invoice needs at least one line and a total above 0.")
    invoice.date = today()
    if invoice.due_date is None or invoice.due_date < invoice.date:
        invoice.due_date = days_from(invoice.date, CompanySettings.load().invoice_due_days)
    invoice.status, invoice.issued_at = Status.ISSUED, timezone.now()
    invoice.save()
    if invoice.installments.exists():
        fix_installments(invoice)
    auto_apply(invoice, by)
    invoice.refresh_payments()  # paid_until, and the due date of the first installment
    return invoice


def split(total, parts):
    """`total` in `parts` whole-shilling amounts; the first takes what doesn't divide."""
    each = (total / parts).quantize(Decimal("1"), rounding=ROUND_DOWN)
    return [total - each * (parts - 1)] + [each] * (parts - 1)


def fix_installments(invoice):
    """At issue: make the parts come to the final total (a subscription draft's lines may have changed since
    its schedule was made: shares in percent are worked out again, other parts scaled), and move any part
    already past due to the issue date, so nothing is overdue the day it is issued."""
    parts = list(invoice.installments.all())
    if sum(p.amount for p in parts) != invoice.total:
        given = sum(p.amount for p in parts)
        shares = [p.percent / 100 if p.percent is not None else p.amount / given for p in parts]
        amounts = [(invoice.total * share).quantize(Decimal("1"), rounding=ROUND_DOWN) for share in shares]
        amounts[-1] += invoice.total - sum(amounts)
        for part, amount in zip(parts, amounts):
            part.amount = amount
    for part in parts:
        part.due_date = max(part.due_date, invoice.date)
    InvoiceInstallment.objects.bulk_update(parts, ["amount", "due_date"])


@service
@transaction.atomic
def issue_invoice(invoice, by):
    """Date it today, give it its number (INV + today) and freeze it. From now on it can be paid."""
    require_role(by, *MONEY)
    return issue(_lock(invoice), by)


@service
@transaction.atomic
def void_invoice(invoice, by, *, reason):
    """Cancel an issued invoice. Its number stays used. Whatever was paid towards it is not lost: it goes back to
    the client as credit, ready for the invoice that replaces it."""
    require_role(by, *MONEY)
    invoice = _lock(invoice)
    if invoice.is_draft:
        raise ValidationError("Delete a draft instead of voiding it.")
    if invoice.is_void:
        raise ValidationError(f"{invoice.label} is already void.")
    if not (reason or "").strip():
        raise ValidationError("Say why it is being voided.")
    release(invoice)
    invoice.status, invoice.voided_at, invoice.void_reason = Status.VOID, timezone.now(), reason.strip()
    invoice.amount_paid, invoice.paid_until = 0, None
    invoice.save(update_fields=["status", "voided_at", "void_reason", "amount_paid", "paid_until", "updated_at"])
    return invoice


@service
@transaction.atomic
def delete_draft(invoice, by):
    require_role(by, *EVERYONE)
    invoice = _lock(invoice)
    assert_draft(invoice)
    invoice.delete()
