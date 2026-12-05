from django.shortcuts import aget_object_or_404
from django.urls import reverse

from apps.billing.selectors import product_plans, product_subscriptions
from apps.pricing.selectors import estimate_vs_actual
from apps.core.http import arender, form_page, paginate, staff_required, wants_partial

from .. import selectors
from ..forms import form_for
from ..models import Project, Service

Kind = Project.Kind


async def _list(request, *, kinds, title, products):
    status, query = request.GET.get("status", "open"), request.GET.get("q", "").strip()
    service = request.GET.get("service", "")
    page = await paginate(selectors.projects_for(status, query, kinds, service), request)
    template = "projects/partials/_project_rows.html" if wants_partial(request, "project-rows") else "projects/project_list.html"
    return await arender(request, template, {"page_obj": page, "q": query, "status": status, "title": title,
                                             "products": products, "service": service,
                                             "services": [s async for s in Service.objects.all()]})


@staff_required()
async def project_list(request):
    """Client work and Dakdot's internal projects."""
    return await _list(request, kinds=(Kind.CLIENT, Kind.INTERNAL), title="Projects", products=False)


@staff_required()
async def product_list(request):
    """Dakdot's own products: what they earn (subscriptions, invoices, other income) and what they cost."""
    return await _list(request, kinds=(Kind.PRODUCT,), title="Products", products=True)


@staff_required()
async def project_detail(request, pk):
    project = await aget_object_or_404(Project.objects.select_related("client", "lead").prefetch_related("services"), pk=pk)
    if project.is_product:
        request.nav_url = reverse("projects:products")
    money = await selectors.money_summary(project)
    context = {"project": project, "money": money, **await selectors.documents(project), **await selectors.secrets(project)}
    if project.kind == Kind.CLIENT:
        context["comparison"] = await estimate_vs_actual(project, money)
    if project.is_product or project.kind == Kind.CLIENT:
        context |= await product_subscriptions(project)
    if project.is_product:
        context |= await product_plans(project)
    return await arender(request, "projects/project_detail.html", context)


TITLES = {Kind.CLIENT: "New client project", Kind.INTERNAL: "New internal project", Kind.PRODUCT: "New product"}


@staff_required()
async def project_create(request):
    """The kind comes from the link (?kind=internal / product; ?client=N is client work) and decides the form."""
    kind = request.GET.get("kind") if request.GET.get("kind") in Kind.values else Kind.CLIENT
    if request.GET.get("client"):
        kind = Kind.CLIENT
    back = reverse("projects:products") if kind == Kind.PRODUCT else reverse("projects:list")
    return await form_page(request, form_class=form_for(kind), title=TITLES[kind],
                           initial={"client": request.GET.get("client")}, cancel_url=back,
                           success_url=lambda p: reverse("projects:detail", args=[p.pk]))


@staff_required()
async def project_edit(request, pk):
    project = await aget_object_or_404(Project.objects.select_related("client"), pk=pk)
    return await form_page(request, form_class=form_for(project.kind), instance=project, title=f"Edit {project.title}",
                           cancel_url=reverse("projects:detail", args=[pk]), success_url=reverse("projects:detail", args=[pk]))
