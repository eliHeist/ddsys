from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import CostItem, Estimate, EstimateCost, EstimateLine


@admin.register(CostItem)
class CostItemAdmin(SimpleHistoryAdmin):
    list_display = ("name", "category", "unit", "unit_cost", "is_active", "updated_at")
    list_filter = ("category", "is_active")
    search_fields = ("name", "supplier")


class CostInline(admin.TabularInline):
    model = EstimateCost
    extra = 0


class LineInline(admin.TabularInline):
    model = EstimateLine
    extra = 0


# Read-mostly: estimates change through the app's services, which apply the pricing rules.
@admin.register(Estimate)
class EstimateAdmin(SimpleHistoryAdmin):
    list_display = ("number", "title", "client", "status", "approved_price", "approved_cost")
    list_filter = ("status",)
    search_fields = ("number", "title", "client__name")
    inlines = (CostInline, LineInline)
    readonly_fields = ("number", "status", "approved_by", "approved_at", "approved_price", "approved_cost",
                       "min_margin_pct", "override_reason")
