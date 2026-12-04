from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone
from simple_history.models import HistoricalRecords

from apps.core.mixins.numbering import NumberedMixin
from apps.core.models import AbstractLine, TimeStampedModel

from .cost_item import CostCategory


class Estimate(NumberedMixin, TimeStampedModel):
    """What a job will cost Dakdot and what to charge for it. Its cost lines (EstimateCost) plus overhead and
    contingency are the total cost; its selling lines (EstimateLine) are what the client is quoted. Once
    approved it becomes a draft quotation, and that quotation can never go below cost, nor below the minimum
    margin unless an admin approved that (pricing.calc, pricing.services, billing.services.quotations)."""

    number_prefix = "EST"
    currency = "UGX"  # shared line templates print it

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        APPROVED = "approved", "Approved"
        QUOTED = "quoted", "Quoted"
        REJECTED = "rejected", "Rejected"

    class Source(models.TextChoices):
        MANUAL = "manual", "By hand"
        AI = "ai", "Drafted with AI"

    number = models.CharField(max_length=20, blank=True, editable=False)
    date = models.DateField(default=timezone.localdate)
    client = models.ForeignKey("clients.Client", on_delete=models.PROTECT, related_name="estimates")
    project = models.ForeignKey("projects.Project", null=True, blank=True, on_delete=models.PROTECT, related_name="estimates")
    title = models.CharField(max_length=150)
    brief = models.TextField(blank=True, help_text="The job as the client described it: what, how many, by when")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    overhead_pct = models.DecimalField("Overhead %", max_digits=5, decimal_places=2, default=Decimal(10),
                                       help_text="Rent, power, data, admin: a share added to the direct costs")
    contingency_pct = models.DecimalField("Contingency %", max_digits=5, decimal_places=2, default=Decimal(0),
                                          help_text="A buffer for what can go wrong (reprints, price rises)")
    target_margin_pct = models.DecimalField("Target margin %", max_digits=5, decimal_places=2, default=Decimal(35),
                                            help_text="The profit, as a share of the price, the suggested price aims for")
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.MANUAL)
    ai_assumptions = models.TextField(blank=True, help_text="What the AI assumed and asked, when it drafted the costs")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_price = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    approved_cost = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True,
                                        help_text="The total cost when approved: what its quotation is checked against")
    min_margin_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, editable=False,
                                         help_text="The company minimum when approved")
    override_reason = models.TextField(blank=True, help_text="Why an admin approved it below the minimum margin")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    history = HistoricalRecords(excluded_fields=["updated_at"])

    class Meta:
        ordering = ("-date", "-created_at")
        constraints = (
            models.UniqueConstraint(fields=("number",), condition=~models.Q(number=""), name="estimate_unique_number"),
        )

    def __str__(self):
        return f"{self.number} {self.title}"

    @property
    def label(self):
        return f"Estimate {self.number}"

    @property
    def is_draft(self):
        return self.status == self.Status.DRAFT

    @property
    def is_override(self):
        return bool(self.override_reason)

    @property
    def total(self):  # the selling total, for shared line templates (prefetch `lines`)
        return sum((line.amount for line in self.lines.all()), Decimal(0))  # pyright: ignore[reportAttributeAccessIssue]


class EstimateCost(models.Model):
    """One cost of the job: 300 A3 pages at 1,200, 6 designer hours at 15,000, 12 months of hosting at 25,000."""

    class Source(models.TextChoices):
        MANUAL = "manual", "Typed in"
        PRICE_LIST = "price_list", "Price list"
        AI = "ai", "AI suggestion"

    estimate = models.ForeignKey(Estimate, on_delete=models.CASCADE, related_name="costs")
    cost_item = models.ForeignKey("pricing.CostItem", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    description = models.CharField(max_length=255)
    category = models.CharField(max_length=12, choices=CostCategory.choices, default=CostCategory.MATERIALS)
    quantity = models.DecimalField(max_digits=12, decimal_places=2, default=1)
    unit = models.CharField(max_length=30, blank=True)
    unit_cost = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    months = models.PositiveSmallIntegerField(default=1, help_text="Recurring fees: months included in this job")
    source = models.CharField(max_length=12, choices=Source.choices, default=Source.MANUAL)
    ai_confidence = models.CharField(max_length=10, blank=True)
    ai_note = models.CharField(max_length=255, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return self.description

    @property
    def amount(self):
        return (self.quantity * self.unit_cost * self.months).quantize(Decimal("1.00"))


class EstimateLine(AbstractLine):
    """A selling line: what the client sees on the quotation."""

    estimate = models.ForeignKey(Estimate, on_delete=models.CASCADE, related_name="lines")

    class Meta(AbstractLine.Meta):
        pass
