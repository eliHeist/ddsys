from datetime import timedelta
from decimal import Decimal

from django.db import models
from django.db.models import Sum
from simple_history.models import HistoricalRecords

from .base_document import BillingDocument


class Invoice(BillingDocument):
    number_prefix = "INV"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ISSUED = "issued", "Issued"
        PARTIAL = "partial", "Partially paid"
        PAID = "paid", "Paid"
        VOID = "void", "Void"

    OPEN = (Status.ISSUED, Status.PARTIAL)

    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    quotation = models.ForeignKey("billing.Quotation", null=True, blank=True, on_delete=models.PROTECT,
                                  related_name="invoices")
    due_date = models.DateField(null=True, blank=True)
    subscription = models.ForeignKey("billing.Subscription", null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="invoices")
    period_start = models.DateField(null=True, blank=True, help_text="Subscriptions: the period this invoice pays for")
    period_end = models.DateField(null=True, blank=True)
    amount_paid = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    paid_until = models.DateField(null=True, blank=True, editable=False,
                                  help_text="Subscriptions: the last day of the period its payments cover, in proportion")

    history = HistoricalRecords(excluded_fields=["updated_at"])

    class Meta(BillingDocument.Meta):
        constraints = (
            models.UniqueConstraint(fields=("number",), condition=~models.Q(number=""), name="invoice_unique_number"),
        )

    @property
    def balance(self):
        return self.total - self.amount_paid

    @property
    def is_open(self):
        return self.status in self.OPEN

    def refresh_payments(self):
        """Paid amount and status from the allocations of valid receipts (payments on it and credit applied to it).
        Call inside the transaction that changed them."""
        self.amount_paid = (self.allocations.filter(receipt__status="valid").aggregate(s=Sum("amount"))["s"]  # pyright: ignore[reportAttributeAccessIssue]
                            or Decimal(0))
        if self.status not in (self.Status.DRAFT, self.Status.VOID):
            if self.amount_paid >= self.total:
                self.status = self.Status.PAID
            elif self.amount_paid > 0:
                self.status = self.Status.PARTIAL
            else:
                self.status = self.Status.ISSUED
        self.paid_until = self.covered_until()
        fields = ["amount_paid", "status", "paid_until", "updated_at"]
        if self.status in self.OPEN and (part := self.next_installment()) is not None:
            self.due_date = part.due_date
            fields.append("due_date")
        self.save(update_fields=fields)

    def next_installment(self):
        """The first installment the payments so far do not cover (None without installments or when paid)."""
        covered = self.amount_paid
        for part in self.installments.all():  # pyright: ignore[reportAttributeAccessIssue]
            if covered < part.amount:
                return part
            covered -= part.amount
        return None

    def installment_rows(self):
        """The installments with how much of each is paid, for pages and the PDF."""
        covered, rows = self.amount_paid, []
        for part in self.installments.all():  # pyright: ignore[reportAttributeAccessIssue]
            part.paid = min(covered, part.amount)
            covered -= part.paid
            rows.append(part)
        return rows

    def covered_until(self):
        """For a subscription period: the last day its payments cover, in proportion to the total. Half of a
        year's invoice paid covers the first half of the year. None if nothing is covered or it is void."""
        if self.status in (self.Status.DRAFT, self.Status.VOID) or not (self.period_start and self.period_end):
            return None
        if self.total <= 0 or self.amount_paid >= self.total:
            return self.period_end if self.total > 0 else None
        days = (self.period_end - self.period_start).days + 1
        covered = int(days * self.amount_paid / self.total)
        return self.period_start + timedelta(days=covered - 1) if covered else None
