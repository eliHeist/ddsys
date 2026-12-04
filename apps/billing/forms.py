from datetime import date
from decimal import Decimal, InvalidOperation

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from apps.clients.models import Client
from apps.core.forms import MoneyField, Styled, clean_number
from apps.billing.models import ProductPlan, Quotation, Subscription
from apps.finance.models import Account
from apps.projects.models import Project


def parse_lines(post):
    """Line specs from the line editor's repeated fields (billing/partials/_line_editor.html)."""
    rows = zip(post.getlist("description"), post.getlist("note"), post.getlist("quantity"),
               post.getlist("unit_price"), post.getlist("lump_sum"))
    specs = []
    for description, note, quantity, unit_price, lump_sum in rows:
        if not description.strip() and not unit_price.strip():
            continue  # an empty row left at the end
        try:
            specs.append({"description": description, "note": note, "quantity": clean_number(quantity, "1"),
                          "unit_price": clean_number(unit_price), "is_lump_sum": lump_sum == "1"})
        except InvalidOperation:
            raise ValidationError(f'"{description or "A line"}": the quantity and price must be numbers.')
    return specs


def parse_installments(post):
    """The payment schedule from the invoice editor (billing/partials/_schedule_editor.html), as specs for
    services.invoices.set_installments. Nothing posted (or "Pay in installments" off) is an empty schedule.
    A share is "50%" or an amount ("500,000")."""
    if post.get("use_installments") != "1":
        return []
    specs = []
    for label, due, share in zip(post.getlist("inst_label"), post.getlist("inst_due"), post.getlist("inst_share")):
        share = share.strip()
        if not (label.strip() or due or share):
            continue
        try:
            due_date = date.fromisoformat(due) if due else None
        except ValueError:
            raise ValidationError(f'"{label or "An installment"}": the due date is not a date.')
        try:
            spec = ({"percent": clean_number(share[:-1])} if share.endswith("%") else {"amount": clean_number(share)})
        except InvalidOperation:
            raise ValidationError(f'"{label or "An installment"}": give an amount (500,000) or a share (50%).')
        specs.append({"label": label, "due_date": due_date, **spec})
    return specs


def installments_for_editor(parts):
    return [{"label": p.label, "due": p.due_date.isoformat(), "share": p.share_label} for p in parts]


def lines_for_editor(lines):
    """Saved lines in the shape the line editor starts from."""
    return [{"description": l.description, "note": l.note, "quantity": l.quantity_label,
             "unit_price": f"{l.unit_price:,.0f}", "lump_sum": l.is_lump_sum} for l in lines]


class DocumentForm(Styled, forms.Form):
    """The header of a quotation or invoice: who it is for and what it says besides the lines."""

    client = forms.ModelChoiceField(queryset=Client.objects.filter(is_active=True))
    project = forms.ModelChoiceField(queryset=Project.objects.select_related("client"), required=False,
                                     help_text="Optional. Must belong to the client.")
    date_limit = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))
    terms = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 4}), help_text="One term per line")

    def __init__(self, *args, date_label="Due date", **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["date_limit"].label = date_label
        self.fields["date_limit"].help_text = "Left empty, it is set from the company settings when issued."


class PaymentForm(forms.Form):
    amount = MoneyField(max_digits=14, decimal_places=2, min_value=Decimal(1))
    date = forms.DateField()
    account = forms.ModelChoiceField(queryset=Account.objects.filter(is_active=True))
    fee = MoneyField(max_digits=14, decimal_places=2, required=False)
    reference = forms.CharField(max_length=80, required=False)
    being_payment_for = forms.CharField(max_length=255, required=False)


class DepositForm(PaymentForm):
    quotation = forms.ModelChoiceField(queryset=Quotation.objects.all(), required=False)
    project = forms.ModelChoiceField(queryset=Project.objects.all(), required=False)
    received_from = forms.CharField(max_length=150, required=False)


class ApplyCreditForm(forms.Form):
    amount = MoneyField(max_digits=14, decimal_places=2, min_value=Decimal(1), required=False)


def _money_fields(accounts, amount=""):
    """Amount, date, account, fee and transaction ID: what every way of receiving money asks."""
    return [
        {"name": "amount", "label": "Amount received", "type": "money", "value": amount, "required": True},
        {"name": "date", "label": "Date received", "type": "date", "value": timezone.localdate().isoformat(), "required": True},
        {"name": "account", "label": "Received into", "type": "select", "required": True,
         "value": accounts[0].pk if accounts else "", "options": [[a.pk, a.name] for a in accounts]},
        {"name": "fee", "label": "Fee taken off (if any)", "type": "money", "value": "0"},
        {"name": "reference", "label": "Transaction ID (mobile money / bank)", "type": "text", "value": ""},
    ]


def deposit_dialog(client, accounts, *, quotations=(), projects=(), quotation=None):
    """Recording money that came before its invoice (on the client's or a quotation's page)."""
    from django.urls import reverse
    fields = _money_fields(accounts)
    fields.append({"name": "quotation", "label": "Deposit on quotation", "type": "select",
                   "value": quotation.pk if quotation else "",
                   "options": [["", "None"]] + [[q.pk, f"{q.number} · {q.total:,.0f}"] for q in quotations]})
    if projects:
        fields.append({"name": "project", "label": "Or for project", "type": "select", "value": "",
                       "options": [["", "None"]] + [[p.pk, p.title] for p in projects]})
    fields.append({"name": "being_payment_for", "label": "Being payment for", "type": "textarea",
                   "value": f"Deposit on quotation {quotation.number}." if quotation else ""})
    return {
        "title": f"Record a deposit from {client.name}",
        "message": "Money paid before its invoice. It goes into the account now and stays as the client's credit. "
                   "Linked to a quotation or project, it pays that invoice automatically when it is issued.",
        "url": reverse("billing:deposit-new", args=[client.pk]), "submit": "Record deposit", "fields": fields,
    }


def apply_credit_dialog(invoice, credit):
    from django.urls import reverse
    usable = min(credit, invoice.balance)
    return {
        "title": f"Apply credit to {invoice.number}",
        "message": f"{invoice.client} has {invoice.currency} {credit:,.0f} on account; the balance due is "
                   f"{invoice.currency} {invoice.balance:,.0f}. The oldest credit is used first. No money moves: it is already in.",
        "url": reverse("billing:invoice-apply-credit", args=[invoice.pk]), "submit": "Apply credit",
        "fields": [{"name": "amount", "label": "Amount to apply", "type": "money", "value": f"{usable:,.0f}", "required": True}],
    }


def receipt_apply_dialog(receipt, open_invoices):
    from django.urls import reverse
    return {
        "title": f"Apply {receipt.number} to an invoice",
        "message": f"{receipt.currency} {receipt.credit:,.0f} of this receipt is credit. Leave the amount empty to use "
                   "as much as the invoice needs.",
        "url": reverse("billing:receipt-apply", args=[receipt.pk]), "submit": "Apply",
        "fields": [
            {"name": "invoice", "label": "Invoice", "type": "select", "required": True,
             "value": open_invoices[0].pk if open_invoices else "",
             "options": [[i.pk, f"{i.number} · owes {i.balance:,.0f}"] for i in open_invoices]},
            {"name": "amount", "label": "Amount (optional)", "type": "money", "value": ""},
        ],
    }


def payment_dialog(invoice, accounts):
    """The action dialog's settings for recording a payment (core/_action_dialog.html)."""
    from django.urls import reverse
    amount, being_for, message = invoice.balance, f"Payment on invoice {invoice.number}.", ""
    rows = invoice.installment_rows()
    if rows:  # suggest the installment that is due next, not the whole balance
        n, part = next((n, p) for n, p in enumerate(rows, 1) if p.paid < p.amount)
        amount = part.amount - part.paid
        name = part.label or f"Installment {n} of {len(rows)}"
        being_for = f"{name} on invoice {invoice.number}."
        message = f"Next due: {name}, {invoice.currency} {amount:,.0f} by {part.due_date:%d/%m/%Y}. "
    return {
        "title": f"Record a payment on {invoice.number}",
        "message": f"{message}Balance due: {invoice.currency} {invoice.balance:,.0f}. The receipt is numbered from the "
                   "payment date. Anything above the balance is kept as the client's credit.",
        "url": reverse("billing:invoice-pay", args=[invoice.pk]),
        "submit": "Record payment",
        "fields": _money_fields(accounts, f"{amount:,.0f}") + [
            {"name": "being_payment_for", "label": "Being payment for", "type": "textarea", "value": being_for},
        ],
    }


def void_dialog(title, url, what):
    return {"title": title, "message": f"{what} keeps its number and stays on record, marked void.", "url": url,
            "submit": "Void", "danger": True,
            "fields": [{"name": "reason", "label": "Why?", "type": "textarea", "value": "", "required": True}]}


INSTALLMENT_CHOICES = [(1, "All at once"), (2, "2 installments"), (3, "3 installments"), (4, "4 installments"),
                       (6, "6 installments"), (12, "12 installments")]


class SubscriptionForm(Styled, forms.Form):
    """A subscription's header. On a plan, the plan gives the lines and interval; custom (no plan), its lines
    come from the line editor (parse_lines)."""

    client = forms.ModelChoiceField(queryset=Client.objects.filter(is_active=True))
    plan = forms.ModelChoiceField(
        queryset=ProductPlan.objects.select_related("product"), required=False, empty_label="Custom: its own price",
        help_text="A plan sets the price and how often it is billed. Custom: set them here.")
    project = forms.ModelChoiceField(
        queryset=Project.objects.select_related("client").exclude(kind=Project.Kind.INTERNAL), required=False,
        label="Product or project", help_text="Custom only (a plan's product is used otherwise): the product, or the client project for a service")
    title = forms.CharField(max_length=150, required=False,
                            help_text='e.g. "Website hosting". On a plan, empty means "Product - Plan".')
    interval_months = forms.TypedChoiceField(label="Bill", coerce=int, choices=Subscription.Interval.choices,
                                             help_text="Custom only: a plan sets this")
    installments = forms.TypedChoiceField(label="Each invoice paid", coerce=int, choices=INSTALLMENT_CHOICES, initial=1,
                                          required=False, empty_value=1,
                                          help_text="Installments are spread evenly over the period, e.g. a year in 3 (one every 4 months)")
    start_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), help_text="The first invoice is made on this day")
    end_date = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}),
                               help_text="Leave empty to continue until ended")
    due_days = forms.IntegerField(min_value=0, max_value=90, initial=7, label="Days to pay each invoice")
    auto_issue = forms.BooleanField(required=False, label="Issue invoices straight away",
                                    help_text="Otherwise each invoice waits as a draft for you to check and issue")
    external_ref = forms.CharField(max_length=80, required=False, label="ID in the product",
                                   help_text="The client's account or tenant ID in the product's app (for the API)")
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}), help_text="Printed on each invoice")

    def __init__(self, *args, current_plan=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Offered plans, plus the one the subscription is on even if it has been retired since.
        offered = Q(is_active=True) | Q(pk=current_plan.pk) if current_plan else Q(is_active=True)
        self.fields["plan"].queryset = self.fields["plan"].queryset.filter(offered)
        self.fields["plan"].label_from_instance = lambda p: f"{p.product.title} · {p.name}"
        self.fields["plan"].widget.attrs["x-model"] = "plan"


class PlanForm(Styled, forms.Form):
    """A plan's header; its price is the line editor's lines (one period's worth)."""

    name = forms.CharField(max_length=100, help_text="e.g. Standard, Premium")
    code = forms.SlugField(max_length=40, help_text="A short fixed key the product's app checks through the API, e.g. premium")
    interval_months = forms.TypedChoiceField(label="Billed", coerce=int, choices=Subscription.Interval.choices,
                                             help_text="The lines are the price of one such period")
    # not "description": the line editor posts its rows' descriptions under that name
    about = forms.CharField(required=False, label="What it includes", widget=forms.Textarea(attrs={"rows": 3}),
                            help_text="For staff; not printed")
    is_active = forms.BooleanField(required=False, initial=True, label="Offered to new subscribers")
    update_subscribers = forms.BooleanField(
        required=False, label="Update current subscribers",
        help_text="Give everyone on this plan the new price and interval from their next invoice. "
                  "Left unticked, they keep what they signed up for.")

    def __init__(self, *args, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not editing:
            del self.fields["update_subscribers"]


class InvoiceAheadForm(forms.Form):
    periods = forms.IntegerField(min_value=2, max_value=24)
    installments = forms.TypedChoiceField(coerce=int, choices=INSTALLMENT_CHOICES)


def invoice_ahead_dialog(subscription):
    """A client paying for several periods at once, in one go or in installments."""
    from django.urls import reverse
    each = subscription.get_interval_months_display().lower()
    unit = {1: "months", 3: "quarters", 6: "half-years", 12: "years"}[subscription.interval_months]
    periods = [[n, f"{n} {unit} ({n * subscription.interval_months} months) · {subscription.amount * n:,.0f}"]
               for n in range(2, 13 if subscription.interval_months == 1 else 6)]
    return {
        "title": "Invoice for a longer period",
        "message": f"One invoice for several periods from {subscription.next_invoice_date:%d/%m/%Y}, for a client "
                   f"paying ahead (billed {each} otherwise). After it, billing carries on when that time is up. "
                   "Installments are spread evenly over the time it covers.",
        "url": reverse("billing:subscription-invoice-ahead", args=[subscription.pk]), "submit": "Make invoice",
        "fields": [
            {"name": "periods", "label": "Covering", "type": "select", "value": periods[0][0], "options": periods},
            {"name": "installments", "label": "Paid", "type": "select", "value": 1,
             "options": [list(c) for c in INSTALLMENT_CHOICES]},
        ],
    }
