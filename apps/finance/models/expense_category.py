from django.db import models


class ExpenseCategory(models.Model):
    name = models.CharField(max_length=80, unique=True)
    is_active = models.BooleanField(default=True)
    cost_category = models.CharField(
        "Counts as", max_length=12, blank=True,
        choices=[("materials", "Materials & printing"), ("staff_time", "Staff time"), ("outsourced", "Outsourced work"),
                 ("transport", "Transport"), ("recurring", "Recurring fees"), ("overhead", "Other costs")],
        help_text="Which estimate cost type its spending is compared with on a project's page")

    class Meta:
        ordering = ("name",)
        verbose_name_plural = "expense categories"

    def __str__(self):
        return self.name
