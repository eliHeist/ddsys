"""What Claude is told about a conversation, and the facts a reply may use.

Sent: Dakdot's own details, this conversation's recent messages, the price list's selling prices and, only when
the number belongs to a client, that client's name, documents, balances, subscriptions and projects. Never sent:
phone numbers or emails of clients, TINs, client notes, project secrets, other clients."""
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from apps.billing.models import Invoice, Quotation, Receipt
from apps.core.models import CompanySettings
from apps.finance.models import Account
from apps.pricing.models import CostItem
from apps.projects.models import Project

from .phones import normalize

RECENT = 20


def _n(value):
    return f"{value:,.0f}"


def _d(value):
    return value.strftime("%d %b %Y") if value else "-"


@dataclass
class Context:
    text: str
    amounts: set = field(default_factory=set)  # every money amount the reply may mention
    documents: dict = field(default_factory=dict)  # number -> this client's issued Invoice / Quotation / Receipt


def build(conversation):
    company = CompanySettings.load()
    amounts, documents = set(), {}
    parts = [f"<dakdot>\nName: {company.legal_name} ({company.name})\nPhone: {company.phone}\nEmail: {company.email}\n"
             f"Address: {company.address}\n"]
    accounts = Account.objects.filter(show_on_documents=True, is_active=True)
    pay = [f"- {a.name}: {a.account_number}" + (f" ({a.account_name})" if a.account_name else "")
           for a in accounts if a.account_number]
    if pay:
        parts.append("Pay to:\n" + "\n".join(pay) + "\n")
    for number in [company.phone, *(a.account_number for a in accounts)]:  # may appear in a reply, are not prices
        digits = re.sub(r"\D", "", number or "")
        if digits:
            amounts.update({Decimal(digits), Decimal(normalize(digits) or 0)})
    parts.append("</dakdot>")

    items = CostItem.objects.filter(is_active=True, sell_price__isnull=False).order_by("category", "name")
    lines = []
    for i in items:
        lines.append(f"- {i.name}: {_n(i.sell_price)} per {i.unit}")
        amounts.add(i.sell_price)
    parts.append("<price_list>\n" + ("\n".join(lines) or "(no selling prices yet)") + "\n</price_list>")

    client = conversation.client
    if client is None:
        parts.append("<client>Unknown contact: this number is not on any client record.</client>")
    else:
        parts.append(_client(client, amounts, documents))

    history = list(conversation.messages.exclude(status="draft").order_by("-created_at", "-pk")[:RECENT])[::-1]
    convo = []
    for m in history:
        who = "Client" if m.direction == "in" else "Dakdot"
        text = m.body or ""
        if m.kind not in ("text", "template"):
            text = f"[{m.get_kind_display()}{': ' + m.media_name if m.media_name else ''}] {text}".strip()
        if m.document:
            text += f" [sent {m.document.number} as PDF]"
        convo.append(f"{who} ({m.sent_at or m.created_at:%d %b %H:%M}): {text}")
    name = f" They call themselves \"{conversation.profile_name}\"." if conversation.profile_name else ""
    parts.append(f"<conversation>{name}\n" + "\n".join(convo) + "\n</conversation>")
    channel = ("Instagram direct messages: keep it short and friendly; a PDF can be attached the same way"
               if conversation.channel == "instagram" else "WhatsApp")
    parts.append(f"<channel>{channel}</channel>")
    parts.append("Draft Dakdot's reply to the client's latest message(s).")
    return Context("\n\n".join(parts), amounts, documents)


def _client(client, amounts, documents):
    out = [f"<client>\nName: {client.name}"]
    if client.contact_person:
        out.append(f"Contact person: {client.contact_person}")
    invoices = (Invoice.objects.filter(client=client).exclude(status__in=("draft", "void"))
                .prefetch_related("installments").order_by("-date")[:10])
    open_rows, paid_rows = [], []
    for inv in invoices:
        documents[inv.number] = inv
        amounts.update({inv.total, inv.amount_paid, inv.balance})
        if inv.is_open:
            row = (f"- {inv.number} ({_d(inv.date)}): total {_n(inv.total)}, paid {_n(inv.amount_paid)}, "
                   f"balance {_n(inv.balance)}, due {_d(inv.due_date)}")
            parts = list(inv.installments.all())
            if parts:
                amounts.update(p.amount for p in parts)
                row += "; installments: " + ", ".join(f"{p.label or 'part'} {_n(p.amount)} due {_d(p.due_date)}" for p in parts)
            open_rows.append(row)
        else:
            paid_rows.append(f"- {inv.number} ({_d(inv.date)}): total {_n(inv.total)}, fully paid")
    owed = sum((i.balance for i in invoices if i.is_open), Decimal(0))
    amounts.add(owed)
    out.append(f"Total balance owed: {_n(owed)}")
    out.append("Open invoices:\n" + ("\n".join(open_rows) or "(none)"))
    if paid_rows:
        out.append("Paid invoices (recent):\n" + "\n".join(paid_rows[:5]))
    quotes = Quotation.objects.filter(client=client, status__in=("issued", "accepted")).order_by("-date")[:5]
    rows = []
    for q in quotes:
        documents[q.number] = q
        amounts.add(q.total)
        rows.append(f"- {q.number} ({_d(q.date)}): {_n(q.total)}, {q.get_status_display().lower()}, valid until {_d(q.valid_until)}")
    if rows:
        out.append("Quotations:\n" + "\n".join(rows))
    receipts = Receipt.objects.filter(client=client, status="valid").select_related("invoice").order_by("-date")[:5]
    rows = []
    for r in receipts:
        documents[r.number] = r
        amounts.add(r.amount)
        rows.append(f"- {r.number} ({_d(r.date)}): received {_n(r.amount)}" + (f" for {r.invoice.number}" if r.invoice_id else ""))
    if rows:
        out.append("Receipts (recent payments):\n" + "\n".join(rows))
    subs = client.subscriptions.filter(status="active")
    rows = [f"- {s.title}: billed every {s.interval_months} month(s), next invoice {_d(s.next_invoice_date)}" for s in subs]
    if rows:
        out.append("Subscriptions:\n" + "\n".join(rows))
    projects = Project.objects.filter(client=client, status__in=("active", "on_hold", "lead")).order_by("-pk")[:5]
    rows = [f"- {p.title}: {p.get_status_display().lower()}" for p in projects]
    if rows:
        out.append("Projects:\n" + "\n".join(rows))
    out.append("</client>")
    return "\n".join(out)


# --- Money amounts in a reply ---
_AMOUNT = re.compile(
    r"(?:UGX|USh|Ushs?|Shs?)\.?\s*(\d[\d,]*(?:\.\d+)?)"  # UGX 50,000
    r"|(?<![\w.,])(\d{1,3}(?:,\d{3})+)(?![\d,])"  # 450,000
    r"|(?<![\w.,])(\d{5,})(?![\d])"  # 450000 (4 digits or fewer are years, quantities)
    r"|(?<![\w.,])(\d+(?:\.\d+)?)\s?([kKmM])\b",  # 450k, 1.2m
    re.IGNORECASE,
)


def amounts_in(text):
    found = set()
    for match in _AMOUNT.finditer(text or ""):
        plain, grouped, long, short, unit = match.groups()
        raw = plain or grouped or long or short
        try:
            value = Decimal(raw.replace(",", ""))
        except InvalidOperation:
            continue
        if unit:
            value *= 1000 if unit.lower() == "k" else 1_000_000
        found.add(value)
    return found


def unknown_amounts(reply, context):
    """Amounts in the reply that are not in the context (Dakdot's phone and account numbers count as known)."""
    allowed = {Decimal(a).quantize(Decimal(1)) for a in context.amounts}
    return {a for a in amounts_in(reply) if a.quantize(Decimal(1)) not in allowed}
