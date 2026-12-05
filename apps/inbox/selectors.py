from django.http import Http404
from django.db.models import OuterRef, Q, Subquery

from apps.billing.models import Invoice, Quotation, Receipt
from apps.clients.models import Client
from apps.pricing.models import Estimate
from apps.pricing.selectors import with_numbers

from .models import Conversation, Message

TABS = [("", "Needs a person"), ("waiting", "Drafts waiting"), ("all", "All")]


def conversations(tab="", query="", channel=""):
    last = Message.objects.filter(conversation=OuterRef("pk")).exclude(status=Message.Status.DRAFT) \
        .order_by("-created_at", "-pk")
    qs = Conversation.objects.select_related("client").annotate(
        preview=Subquery(last.values("body")[:1]), preview_kind=Subquery(last.values("kind")[:1]),
        preview_direction=Subquery(last.values("direction")[:1]))
    if tab == "waiting":
        qs = qs.filter(status=Conversation.Status.WAITING)
    elif tab != "all":
        qs = qs.filter(status__in=Conversation.ATTENTION)
    if channel:
        qs = qs.filter(channel=channel)
    if query:
        qs = qs.filter(Q(profile_name__icontains=query) | Q(external_id__icontains=query.lstrip("+").replace(" ", ""))
                       | Q(client__name__icontains=query))
    return qs.order_by("-last_message_at", "-pk")


def attention_count():
    """For the menu badge (sync: the nav context processor runs while the template renders)."""
    return Conversation.objects.filter(status__in=Conversation.ATTENTION).count()


async def conversation(pk):
    try:
        return await Conversation.objects.select_related("client").aget(pk=pk)
    except Conversation.DoesNotExist:
        raise Http404


async def thread(conv):
    """(sent and received messages, the waiting draft or None)."""
    rows = [m async for m in conv.messages.select_related("sent_by", "invoice", "quotation", "receipt")
            .order_by("created_at", "pk")]
    draft = next((m for m in reversed(rows) if m.status == Message.Status.DRAFT), None)
    return [m for m in rows if m.status != Message.Status.DRAFT], draft


async def client_panel(client):
    """What staff need beside the chat: balance, documents to send as PDF, and the price room on estimates."""
    if client is None:
        return None
    invoices = [i async for i in Invoice.objects.filter(client=client).exclude(status__in=("draft", "void"))
                .order_by("-date")[:8]]
    quotations = [q async for q in Quotation.objects.filter(client=client, status__in=("issued", "accepted"))
                  .order_by("-date")[:5]]
    receipts = [r async for r in Receipt.objects.filter(client=client, status="valid").order_by("-date")[:5]]
    estimates = [e async for e in Estimate.objects.filter(client=client, status__in=("approved", "quoted"))
                 .prefetch_related("costs", "lines").order_by("-date")[:5]]
    return {
        "balance": sum((i.balance for i in invoices if i.is_open), 0),
        "invoices": invoices, "quotations": quotations, "receipts": receipts,
        "estimates": await with_numbers(estimates),
        "documents": [(f"invoice:{i.pk}", f"{i.number} · {i.total:,.0f}") for i in invoices]
        + [(f"quotation:{q.pk}", f"{q.number} · {q.total:,.0f}") for q in quotations]
        + [(f"receipt:{r.pk}", f"{r.number} · {r.amount:,.0f}") for r in receipts],
    }


async def client_choices():
    return [(c.pk, c.name) async for c in Client.objects.filter(is_active=True).order_by("name").only("pk", "name")]
