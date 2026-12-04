from decimal import Decimal

from django.conf import settings
from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.models import AbstractLine, TimeStampedModel


class ProductPlan(TimeStampedModel):
    """What a product sells: "Standard, 150,000 a month". Its lines are the price of one period of
    `interval_months`. A subscription on a plan copies the lines when it starts, so changing a plan's price
    leaves its subscribers on theirs unless the change is pushed to them (services.plans.update_plan).
    A subscription with no plan is a custom one: its own lines and interval.

    `code` is how the product's app recognises the plan through the API ("premium" unlocks X).
    """

    product = models.ForeignKey("projects.Project", on_delete=models.PROTECT, related_name="plans",
                                limit_choices_to={"kind": "product"})
    name = models.CharField(max_length=100, help_text="e.g. Standard, Premium")
    code = models.SlugField(max_length=40, help_text="A short fixed key the product's app checks, e.g. premium")
    interval_months = models.PositiveSmallIntegerField("Billed", default=1, choices=[
        (1, "Monthly"), (3, "Every 3 months"), (6, "Every 6 months"), (12, "Yearly")])
    description = models.TextField(blank=True, help_text="What the plan includes (for staff; not printed)")
    is_active = models.BooleanField("Offered", default=True, help_text="Retired plans keep their subscribers but take no new ones")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    history = HistoricalRecords(excluded_fields=["updated_at"])

    class Meta:
        ordering = ("-is_active", "name")
        constraints = (models.UniqueConstraint(fields=("product", "code"), name="plan_unique_code_per_product"),)

    def __str__(self):
        return f"{self.product.title} · {self.name}"

    @property
    def amount(self):
        """The price of one period (prefetch `lines`)."""
        return sum((line.amount for line in self.lines.all()), Decimal(0))  # pyright: ignore[reportAttributeAccessIssue]

    @property
    def total(self):  # shared line templates read `total`
        return self.amount

    @property
    def monthly_value(self):
        return (self.amount / self.interval_months).quantize(Decimal("1"))


class PlanLine(AbstractLine):
    """A line of a plan's price, copied onto each subscription that takes the plan."""

    plan = models.ForeignKey(ProductPlan, on_delete=models.CASCADE, related_name="lines")

    class Meta(AbstractLine.Meta):
        pass
