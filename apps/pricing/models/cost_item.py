from django.conf import settings
from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.models import TimeStampedModel


class CostCategory(models.TextChoices):
    MATERIALS = "materials", "Materials & printing"
    STAFF_TIME = "staff_time", "Staff time"
    OUTSOURCED = "outsourced", "Outsourced work"
    TRANSPORT = "transport", "Transport"
    RECURRING = "recurring", "Recurring fees"
    OVERHEAD = "overhead", "Other costs"


class CostItem(TimeStampedModel):
    """One entry of the price list: what something costs Dakdot, and (optionally) what we sell it for.
    "Pull-up banner, per piece: costs 180,000, sold at 245,000", "Domain (.com), per year: 45,000 / 80,000",
    "Designer, per hour: 15,000" (a cost only). Estimates pick from it so the same thing is costed and priced the
    same way every time; `updated_at` shows how fresh the prices are. A selling price must be above the cost."""

    name = models.CharField(max_length=150)
    category = models.CharField(max_length=12, choices=CostCategory.choices, default=CostCategory.MATERIALS)
    unit = models.CharField(max_length=30, default="piece", help_text="What one unit is: page, piece, hour, month, trip")
    unit_cost = models.DecimalField(max_digits=14, decimal_places=2, help_text="What one unit costs us")
    sell_price = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True,
                                     help_text="What we charge clients for one unit. Empty for things we don't sell on their own (staff time, transport)")
    supplier = models.CharField(max_length=150, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField("In use", default=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    history = HistoricalRecords(excluded_fields=["updated_at"])

    class Meta:
        ordering = ("category", "name")

    def __str__(self):
        return f"{self.name} ({self.unit_cost:,.0f} per {self.unit})"

    @property
    def margin(self):
        """Profit as a share of the selling price, or None without one."""
        from apps.pricing.calc import margin_pct
        return margin_pct(self.sell_price, self.unit_cost) if self.sell_price else None

    @property
    def profit(self):
        return self.sell_price - self.unit_cost if self.sell_price else None
