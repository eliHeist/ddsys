from django.db import models


class InvoiceInstallment(models.Model):
    """One part of an invoice paid in installments: how much is due by when. The parts add up to the total.
    Payments fill them in order, and the invoice's `due_date` follows the first part not yet covered
    (Invoice.refresh_payments), so "overdue" everywhere means "behind on its installments"."""

    invoice = models.ForeignKey("billing.Invoice", on_delete=models.CASCADE, related_name="installments")
    label = models.CharField(max_length=60, blank=True, help_text='e.g. "Deposit", "On delivery"')
    due_date = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True,
                                  help_text="Set when it was entered as a share of the total, so it follows the total")

    class Meta:
        ordering = ("due_date", "id")

    def __str__(self):
        return f"{self.label or 'Installment'}: {self.amount:,.0f} due {self.due_date:%d/%m/%Y}"

    @property
    def share_label(self):
        """How the editor shows it: "50%" or "500,000"."""
        if self.percent is not None:
            text = f"{self.percent:f}".rstrip("0").rstrip(".")
            return f"{text}%"
        return f"{self.amount:,.0f}"
