from django.shortcuts import aget_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.billing.forms import lines_for_editor, parse_lines
from apps.core.http import (arender, avalidate, error_response, form_errors, hx_redirect, paginate, redirect_with_message,
                            service_errors, staff_required, wants_partial)
from apps.core.models import CompanySettings
from apps.core.permissions import ADMINS, MONEY
from apps.projects.models import Project

from .. import selectors, services
from ..ai.base import ai_available
from ..forms import (CATEGORY_CHOICES, EstimateForm, SetPriceForm, approve_dialog, costs_for_editor, parse_costs,
                     price_list_for_editor, set_price_dialog)
from ..models import Estimate


@staff_required()
async def estimate_list(request):
    status, query = request.GET.get("status", ""), request.GET.get("q", "").strip()
    page = await paginate(selectors.estimates_for(status, query), request)
    await selectors.with_numbers(page.object_list)
    template = "pricing/partials/_estimate_rows.html" if wants_partial(request, "estimate-rows") else "pricing/estimate_list.html"
    return await arender(request, template, {"page_obj": page, "q": query, "status": status})


@staff_required()
async def estimate_detail(request, pk):
    estimate = await selectors.estimate_detail(pk)
    is_admin = request.actor.is_superuser or request.staff.role in ADMINS
    return await arender(request, "pricing/estimate_detail.html", {
        "est": estimate, "n": estimate.numbers, "ai": ai_available(),
        "approve_dialog": approve_dialog(estimate, estimate.numbers, is_admin=is_admin) if estimate.is_draft else None,
        "price_dialog": set_price_dialog(estimate, estimate.numbers) if estimate.is_draft and estimate.total else None,
        "live_quotation": next((q for q in estimate.quotations.all() if q.status != "void"), None),
    })


async def _editor(request, estimate=None):
    if request.method == "POST":
        form = EstimateForm(request.POST)
        if not await avalidate(form):
            return await error_response(request, form_errors(form))
        data = form.cleaned_data
        fields = {**data, "costs": parse_costs(request.POST), "lines": parse_lines(request.POST)}
        saved = await (services.update_estimate(estimate, request.actor, **fields) if estimate
                       else services.create_estimate(request.actor, **fields))
        return hx_redirect(request, reverse("pricing:estimate", args=[saved.pk]))
    settings = await CompanySettings.aload()
    if estimate:
        initial = {f: getattr(estimate, f) for f in ("title", "brief", "overhead_pct", "contingency_pct", "target_margin_pct")}
        initial |= {"client": estimate.client_id, "project": estimate.project_id}
        costs = costs_for_editor([c async for c in estimate.costs.all()])
        rows = lines_for_editor([l async for l in estimate.lines.all()])
    else:
        project_id, client_id = request.GET.get("project"), request.GET.get("client")
        if project_id and not client_id:
            project = await Project.objects.filter(pk=project_id).afirst()
            client_id = project.client_id if project else None
        initial = {"client": client_id, "project": project_id, "overhead_pct": settings.default_overhead_pct,
                   "contingency_pct": 0, "target_margin_pct": settings.default_target_margin_pct}
        costs, rows = [], []
    form = EstimateForm(initial=initial)
    price_list = price_list_for_editor([i async for i in selectors.price_list()])
    return await arender(request, "pricing/estimate_form.html", {
        "form": form, "est": estimate, "rows": rows, "price_list": price_list, "categories": CATEGORY_CHOICES,
        "editor_cfg": {"costs": costs, "priceList": price_list, "minMargin": float(settings.min_margin_pct),
                       "pcts": {"overhead": float(initial["overhead_pct"]), "contingency": float(initial["contingency_pct"]),
                                "target_margin": float(initial["target_margin_pct"])}},
        "title": f"Edit {estimate.label}" if estimate else "New estimate",
        "cancel_url": reverse("pricing:estimate", args=[estimate.pk]) if estimate else reverse("pricing:estimates"),
    })


@staff_required()
@service_errors
async def estimate_create(request):
    return await _editor(request)


@staff_required()
@service_errors
async def estimate_edit(request, pk):
    return await _editor(request, await aget_object_or_404(Estimate, pk=pk))


def _back(request, pk, message):
    return redirect_with_message(request, reverse("pricing:estimate", args=[pk]), message)


@staff_required()
@require_POST
@service_errors
async def estimate_delete(request, pk):
    await services.delete_draft(await aget_object_or_404(Estimate, pk=pk), request.actor)
    return redirect_with_message(request, reverse("pricing:estimates"), "Draft estimate deleted.")


@staff_required()
@require_POST
@service_errors
async def estimate_fill(request, pk):
    mode = "single" if request.POST.get("mode") == "single" else "each"
    await services.fill_prices(await aget_object_or_404(Estimate, pk=pk), request.actor, mode=mode)
    return _back(request, pk, "Selling lines filled in at the target margin. Rename or merge them as you like.")


@staff_required()
@require_POST
@service_errors
async def estimate_set_price(request, pk):
    form = SetPriceForm(request.POST)
    if not await avalidate(form):
        return await error_response(request, form_errors(form))
    numbers = await services.set_price(await aget_object_or_404(Estimate, pk=pk), request.actor,
                                       total=form.cleaned_data["total"])
    message = f"Price set to {numbers.price:,.0f}: {numbers.margin}% margin."
    if numbers.state == "below_minimum":
        message += " That is below the minimum: only an admin can approve it."
    return _back(request, pk, message)


@staff_required(*MONEY)
@require_POST
@service_errors
async def estimate_approve(request, pk):
    estimate = await services.approve_estimate(await aget_object_or_404(Estimate, pk=pk), request.actor,
                                               override_reason=request.POST.get("override_reason", ""))
    return _back(request, pk, "Approved below the minimum margin (reason recorded)." if estimate.is_override else "Estimate approved.")


@staff_required()
@require_POST
@service_errors
async def estimate_reopen(request, pk):
    await services.reopen_estimate(await aget_object_or_404(Estimate, pk=pk), request.actor)
    return _back(request, pk, "Back to a draft. Its approval was cleared.")


@staff_required()
@require_POST
@service_errors
async def estimate_reject(request, pk):
    await services.reject_estimate(await aget_object_or_404(Estimate, pk=pk), request.actor)
    return _back(request, pk, "Marked rejected.")


@staff_required()
@require_POST
@service_errors
async def estimate_quote(request, pk):
    quotation = await services.make_quotation(await aget_object_or_404(Estimate, pk=pk), request.actor)
    return redirect_with_message(request, reverse("billing:quotation-edit", args=[quotation.pk]),
                                 "Draft quotation made from the estimate. It can't go below the estimate's approved cost.")


@staff_required()
@require_POST
@service_errors
async def estimate_ai(request, pk):
    estimate = await aget_object_or_404(Estimate, pk=pk)
    added = await services.draft_with_ai(estimate, request.actor, brief=request.POST.get("brief", ""))
    return _back(request, pk, f"The AI suggested {added} cost{'s' * (added != 1)}. Check each one, especially those marked as AI suggestions.")
