"""A product's plans: made and changed from the product's page. There is no plan page of its own: the product
page lists them, and the form is the whole story."""
from django.shortcuts import aget_object_or_404
from django.urls import reverse

from apps.billing.forms import PlanForm, lines_for_editor, parse_lines
from apps.billing.models import ProductPlan
from apps.billing.services import plans
from apps.core.http import (arender, avalidate, error_response, form_errors, redirect_with_message, service_errors,
                            staff_required)
from apps.core.permissions import MONEY
from apps.projects.models import Project


def _back(product_pk):
    return reverse("projects:detail", args=[product_pk]) + "#plans"


async def _editor(request, product, plan=None):
    if request.method == "POST":
        form = PlanForm(request.POST, editing=plan is not None)
        if not await avalidate(form):
            return await error_response(request, form_errors(form))
        fields = {**form.cleaned_data, "lines": parse_lines(request.POST)}
        fields["description"] = fields.pop("about")
        if plan is None:
            fields.pop("update_subscribers", None)
            saved = await plans.create_plan(request.actor, product=product, **fields)
            message = f"Plan {saved.name} added."
        else:
            changed = await plans.update_plan(plan, request.actor, **fields)
            message = f"Plan {plan.name} saved" + (f", and {changed} subscriber{'s' * (changed != 1)} updated." if changed else ".")
        return redirect_with_message(request, _back(product.pk), message)
    if plan:
        initial = {f: getattr(plan, f) for f in ("name", "code", "interval_months", "is_active")} | {"about": plan.description}
        rows = lines_for_editor([line async for line in plan.lines.all()])
        subscribers = await plan.subscriptions.exclude(status="ended").acount()
    else:
        initial, rows, subscribers = {"is_active": True, "interval_months": 1}, [], 0
    return await arender(request, "billing/plan_form.html", {
        "form": PlanForm(initial=initial, editing=plan is not None), "rows": rows, "plan": plan, "product": product,
        "subscribers": subscribers, "cancel_url": _back(product.pk),
        "title": f"Edit {plan.name} · {product.title}" if plan else f"New plan · {product.title}",
    })


@staff_required(*MONEY)
@service_errors
async def plan_create(request, product_pk):
    product = await aget_object_or_404(Project, pk=product_pk, kind=Project.Kind.PRODUCT)
    return await _editor(request, product)


@staff_required(*MONEY)
@service_errors
async def plan_edit(request, pk):
    plan = await aget_object_or_404(ProductPlan.objects.select_related("product"), pk=pk)
    return await _editor(request, plan.product, plan)
