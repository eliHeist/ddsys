from decimal import Decimal, InvalidOperation

from django import forms
from django.core.exceptions import ValidationError

from apps.clients.models import Client
from apps.core.forms import MoneyField, Styled, clean_number
from apps.projects.models import Project

from .models import CostCategory, CostItem

PCT = {"max_digits": 5, "decimal_places": 2, "min_value": Decimal(0), "max_value": Decimal("99.99")}


class EstimateForm(Styled, forms.Form):
    client = forms.ModelChoiceField(queryset=Client.objects.filter(is_active=True))
    project = forms.ModelChoiceField(queryset=Project.objects.select_related("client").exclude(kind=Project.Kind.PRODUCT),
                                     required=False, help_text="Optional. Must belong to the client.")
    title = forms.CharField(max_length=150, help_text="e.g. Graduation package 2026")
    # not "description": the selling line editor posts its rows under that name
    brief = forms.CharField(required=False, label="The job", widget=forms.Textarea(attrs={"rows": 4}),
                            help_text="What the client asked for: items, quantities, sizes, deadline. The AI drafts from this.")
    overhead_pct = forms.DecimalField(label="Overhead %", **PCT)
    contingency_pct = forms.DecimalField(label="Contingency %", initial=0, **PCT)
    target_margin_pct = forms.DecimalField(label="Target margin %", **PCT)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("overhead_pct", "contingency_pct", "target_margin_pct"):
            self.fields[name].widget.attrs["x-model.number"] = name.removesuffix("_pct")


def parse_costs(post):
    """Cost rows from the cost editor (pricing/partials/_cost_editor.html), as specs for the services."""
    fields = ("cost_description", "cost_category", "cost_quantity", "cost_unit", "cost_unit_cost", "cost_months",
              "cost_item", "cost_source", "cost_ai_confidence", "cost_ai_note")
    specs = []
    for row in zip(*(post.getlist(f) for f in fields)):
        description, category, quantity, unit, unit_cost, months, item, source, confidence, note = row
        if not description.strip() and not unit_cost.strip():
            continue
        try:
            specs.append({"description": description, "category": category, "quantity": clean_number(quantity, "1"),
                          "unit": unit, "unit_cost": clean_number(unit_cost), "months": int(months or 1),
                          "cost_item_id": int(item) if item else None, "source": source,
                          "ai_confidence": confidence, "ai_note": note})
        except (InvalidOperation, ValueError):
            raise ValidationError(f'"{description or "A cost"}": quantity, cost and months must be numbers.')
    return specs


def costs_for_editor(costs):
    return [{"description": c.description, "category": c.category, "quantity": f"{c.quantity:f}".rstrip("0").rstrip("."),
             "unit": c.unit, "unit_cost": f"{c.unit_cost:,.0f}", "months": c.months, "item": c.cost_item_id or "",
             "source": c.source, "confidence": c.ai_confidence, "note": c.ai_note} for c in costs]


def price_list_for_editor(items):
    return [{"id": i.pk, "name": i.name, "category": i.category, "unit": i.unit, "unit_cost": f"{i.unit_cost:,.0f}",
             "sell_price": f"{i.sell_price:,.0f}" if i.sell_price else ""} for i in items]


class CostItemForm(Styled, forms.ModelForm):
    unit_cost = MoneyField(label="We pay (per unit)", max_digits=14, decimal_places=2, min_value=Decimal(0))
    sell_price = MoneyField(label="We sell at (per unit)", max_digits=14, decimal_places=2, min_value=Decimal(1),
                            required=False, help_text="Leave empty for costs we don't sell on their own (staff time, transport)")

    class Meta:
        model = CostItem
        fields = ("name", "category", "unit", "unit_cost", "sell_price", "supplier", "notes", "is_active")

    def clean(self):
        data = super().clean()
        cost, sell = data.get("unit_cost"), data.get("sell_price")
        if sell is not None and cost is not None and sell <= cost:
            raise ValidationError(f"The selling price ({sell:,.0f}) must be above what we pay ({cost:,.0f}): "
                                  "selling it would make no profit.")
        return data


def approve_dialog(estimate, numbers, *, is_admin):
    from django.urls import reverse
    below = numbers.state == "below_minimum"
    message = (f"Price {numbers.price:,.0f}, cost {numbers.cost:,.0f}: profit {numbers.profit:,.0f} ({numbers.margin}%). "
               "Its quotation can never go below this cost.")
    fields = []
    if below:
        message += (f" That is below the {numbers.min_margin:g}% minimum: "
                    + ("say why it is approved anyway." if is_admin else "only an admin can approve it."))
        fields = [{"name": "override_reason", "label": "Why approve it below the minimum?", "type": "textarea",
                   "value": "", "required": True}]
    return {"title": f"Approve {estimate.label}", "message": message, "fields": fields, "submit": "Approve",
            "url": reverse("pricing:estimate-approve", args=[estimate.pk]), "danger": below}


def set_price_dialog(estimate, numbers):
    from django.urls import reverse
    return {"title": "Set the price", "url": reverse("pricing:estimate-set-price", args=[estimate.pk]), "submit": "Set price",
            "message": f"Every selling line is scaled to the new total. Cost {numbers.cost:,.0f}; lowest price without "
                       f"an admin {numbers.floor:,.0f} ({numbers.min_margin:g}% margin); suggested {numbers.suggested:,.0f}.",
            "fields": [{"name": "total", "label": "New total (UGX)", "type": "money", "value": f"{numbers.price:,.0f}",
                        "required": True}]}


class SetPriceForm(forms.Form):
    total = MoneyField(max_digits=14, decimal_places=2, min_value=Decimal(1))


CATEGORY_CHOICES = list(CostCategory.choices)
