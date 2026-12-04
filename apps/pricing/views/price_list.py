from django.shortcuts import aget_object_or_404
from django.urls import reverse

from apps.core.models import CompanySettings
from apps.core.http import arender, form_page, staff_required
from apps.core.permissions import MONEY

from .. import selectors
from ..forms import CostItemForm
from ..models import CostItem


@staff_required()
async def cost_item_list(request):
    show_all = request.GET.get("all") == "1"
    items = [i async for i in selectors.price_list(include_retired=show_all)]
    min_margin = (await CompanySettings.aload()).min_margin_pct
    return await arender(request, "pricing/cost_item_list.html", {"items": items, "show_all": show_all, "min_margin": min_margin})


class _Saving(CostItemForm):
    """Records who changed a price (form_page saves the form itself)."""

    def __init__(self, *args, actor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.actor = actor

    def save(self, commit=True):
        self.instance.updated_by = self.actor
        return super().save(commit)


def _form(actor):
    return lambda *args, **kwargs: _Saving(*args, actor=actor, **kwargs)


@staff_required(*MONEY)
async def cost_item_new(request):
    return await form_page(request, form_class=_form(request.actor), title="New price list item",
                           cancel_url=reverse("pricing:price-list"), success_url=reverse("pricing:price-list"))


@staff_required(*MONEY)
async def cost_item_edit(request, pk):
    item = await aget_object_or_404(CostItem, pk=pk)
    return await form_page(request, form_class=_form(request.actor), instance=item, title=f"Edit {item.name}",
                           cancel_url=reverse("pricing:price-list"), success_url=reverse("pricing:price-list"))
