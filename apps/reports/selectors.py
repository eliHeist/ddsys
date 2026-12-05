from datetime import date, timedelta
from decimal import ROUND_DOWN, Decimal

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from apps.billing import selectors as billing
from apps.billing.models import Invoice, Quotation, Receipt
from apps.clients.models import Client
from apps.finance import selectors as finance
from apps.finance.models import Expense, Transaction
from apps.projects.models import Project, Service


UPCOMING_DAYS = 7


async def dashboard(can_see_money):
    """The dashboard: what needs a person now (on top of the header's alerts, which the template shows too) and
    what is coming up in the next week, by day. Money figures are on the Reports page."""
    from apps.billing.models import Subscription
    from apps.pricing.models import Estimate
    from apps.social.models import Post

    today = timezone.localdate()
    soon = today + timedelta(days=UPCOMING_DAYS)
    attention = []

    async def add(queryset, one, many, url):
        count = await queryset.acount()
        if count:
            attention.append({"count": count, "text": one if count == 1 else many.format(n=count), "url": url})

    await add(Quotation.objects.filter(status=Quotation.Status.ISSUED), "1 quotation waiting on the client",
              "{n} quotations waiting on the client", reverse("billing:quotations") + "?status=open")
    await add(Invoice.objects.filter(status=Invoice.Status.DRAFT), "1 draft invoice to check and issue",
              "{n} draft invoices to check and issue", reverse("billing:invoices") + "?status=draft")
    if can_see_money:
        await add(Estimate.objects.filter(status=Estimate.Status.DRAFT), "1 estimate to price and approve",
                  "{n} estimates to price and approve", reverse("pricing:estimates"))

    upcoming = []

    def at(day, kind, text, url, meta=""):
        upcoming.append({"day": day, "kind": kind, "text": text, "url": url, "meta": meta})

    async for i in (Invoice.objects.filter(status__in=Invoice.OPEN, due_date__gte=today, due_date__lte=soon)
                    .select_related("client")):
        at(i.due_date, "Payment due", f"{i.label} · {i.client}", reverse("billing:invoice", args=[i.pk]), i.balance)
    async for sub in (Subscription.objects.filter(status=Subscription.Status.ACTIVE, next_invoice_date__lte=soon)
                      .select_related("client")):
        at(max(sub.next_invoice_date, today), "Billing", f"{sub.title} · {sub.client}",
           reverse("billing:subscription", args=[sub.pk]))
    async for q in Quotation.objects.filter(status=Quotation.Status.ISSUED, valid_until__gte=today,
                                            valid_until__lte=soon).select_related("client"):
        at(q.valid_until, "Quote ends", f"{q.label} · {q.client}", reverse("billing:quotation", args=[q.pk]))
    async for post in Post.objects.filter(status__in=(Post.Status.DRAFT, Post.Status.APPROVED),
                                          scheduled_at__date__gte=today, scheduled_at__date__lte=soon):
        local = timezone.localtime(post.scheduled_at)
        at(local.date(), "Post", post.title, reverse("social:post", args=[post.pk]),
           f"{local:%H:%M} · {post.get_status_display().lower()}")
    async for p in Project.objects.filter(status=Project.Status.ACTIVE, due_date__gte=today, due_date__lte=soon):
        at(p.due_date, "Project due", p.title, reverse("projects:detail", args=[p.pk]))
    upcoming.sort(key=lambda row: (row["day"], row["kind"]))
    days = []
    for row in upcoming:
        if not days or days[-1]["day"] != row["day"]:
            days.append({"day": row["day"], "rows": []})
        days[-1]["rows"].append(row)

    return {
        "today": today,
        "attention": attention,
        "overdue": [i async for i in Invoice.objects.filter(status__in=Invoice.OPEN, due_date__lt=today)
                    .select_related("client").order_by("due_date")[:6]],
        "days": days,
        "projects": [p async for p in Project.objects.filter(status=Project.Status.ACTIVE)
                     .select_related("client").prefetch_related("services").order_by("due_date")[:8]],
    }


async def search(query, limit=6):
    """A few hits of each kind for the search box in the header."""
    if len(query) < 2:
        return []
    groups = [
        ("Clients", "clients:detail", [c async for c in Client.objects.filter(
            Q(name__icontains=query) | Q(contact_person__icontains=query) | Q(phone__icontains=query))[:limit]],
         lambda c: (c.name, c.contact_person)),
        ("Projects", "projects:detail", [p async for p in Project.objects.select_related("client").filter(
            Q(title__icontains=query) | Q(client__name__icontains=query))[:limit]], lambda p: (p.title, p.client.name if p.client else "Dakdot's own work")),
        ("Invoices", "billing:invoice", [i async for i in Invoice.objects.select_related("client").filter(
            Q(number__icontains=query) | Q(client__name__icontains=query))[:limit]],
         lambda i: (i.label, f"{i.client.name} · {i.get_status_display()}")),
        ("Quotations", "billing:quotation", [q async for q in Quotation.objects.select_related("client").filter(
            Q(number__icontains=query) | Q(client__name__icontains=query))[:limit]],
         lambda q: (q.label, f"{q.client.name} · {q.get_status_display()}")),
        ("Receipts", "billing:receipt", [r async for r in Receipt.objects.filter(
            Q(number__icontains=query) | Q(reference__icontains=query) | Q(received_from__icontains=query))[:limit]],
         lambda r: (r.number, f"{r.received_from} · {r.amount:,.0f}")),
    ]
    return [{"title": title, "url_name": url_name, "items": [(o.pk, *describe(o)) for o in objs]}
            for title, url_name, objs, describe in groups if objs]


# --- Reports: money figures and income by service (MONEY roles) ---

NOT_TAGGED = {"key": "none", "name": "Not tagged"}


def _months_back(today, count):
    """The first day of each of the last `count` months, oldest first, this month last."""
    firsts, year, month = [], today.year, today.month
    for _ in range(count):
        firsts.append(date(year, month, 1))
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return firsts[::-1]


def split_by_service(amount, services):
    """A payment's amount shared equally between its project's services (codes), the rounding on the first; with
    no service it is all "none". Returns {code: Decimal}."""
    if not services:
        return {"none": amount}
    part = (amount / len(services)).quantize(Decimal("1"), rounding=ROUND_DOWN)
    shares = {code: part for code in services}
    shares[services[0]] += amount - part * len(services)
    return shares


async def income_by_service(today=None, months=12):
    """Money clients paid (valid receipts, by receipt date, full amount before fees) and other income with a
    project, per month for the last `months` months, per service. A receipt belongs to the project it names, or
    its invoice's or quotation's project. Returns (month firsts, series in the fixed service order + Not tagged)."""
    today = today or timezone.localdate()
    firsts = _months_back(today, months)
    index = {(d.year, d.month): n for n, d in enumerate(firsts)}
    services = [s async for s in Service.objects.all()]
    tags = {}
    async for project_id, code in Project.services.through.objects.values_list("project_id", "service__code").order_by(
            "service__sort_order"):
        tags.setdefault(project_id, []).append(code)
    totals = {s.code: [Decimal(0)] * months for s in services} | {"none": [Decimal(0)] * months}

    def add(day, amount, project_id):
        n = index.get((day.year, day.month))
        if n is None:
            return
        for code, value in split_by_service(Decimal(amount), tags.get(project_id, [])).items():
            totals.setdefault(code, [Decimal(0)] * months)[n] += value

    receipts = (Receipt.objects.filter(status=Receipt.Status.VALID, date__gte=firsts[0])
                .values_list("date", "amount", "project_id", "invoice__project_id", "quotation__project_id"))
    async for day, amount, own, via_invoice, via_quote in receipts:
        add(day, amount, own or via_invoice or via_quote)
    others = Transaction.objects.filter(is_void=False, kind=Transaction.Kind.OTHER_INCOME, date__gte=firsts[0])
    async for day, amount, project_id in others.values_list("date", "amount", "project_id"):
        add(day, amount, project_id)
    series = [{"key": s.code, "name": s.name, "values": totals[s.code]} for s in services]
    series.append({**NOT_TAGGED, "values": totals["none"]})
    return firsts, series


async def reports(today=None):
    from apps.core import charts

    today = today or timezone.localdate()
    firsts, series = await income_by_service(today)
    year_series = [{"key": s["key"], "name": s["name"], "value": sum(s["values"])} for s in series]
    return {
        "today": today,
        "outstanding": await billing.outstanding(),
        "month": await finance.month_totals(today.year, today.month),
        "accounts": await finance.balances(),
        "income_chart": charts.stacked([d.strftime("%b") for d in firsts], series),
        "income_share": charts.share(year_series),
        "year_income": sum(s["value"] for s in year_series),
        "period": (firsts[0], today),
    }
