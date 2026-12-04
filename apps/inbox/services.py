"""The inbox's writes: storing what WhatsApp sends us, Claude's drafts, deciding what may go out on its own, and
sending. Services are sync (call `.sync()` from tests and commands, `await` from views); the AI and WhatsApp
calls run outside database transactions so a slow answer never holds a lock."""
import logging
import mimetypes
import time
from datetime import UTC, datetime, timedelta

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from apps.billing.models import Invoice, Quotation, Receipt
from apps.clients.models import Client
from apps.core.async_utils import service
from apps.core.permissions import EVERYONE, require_role

from . import context as ctx_module
from . import whatsapp
from .ai.replier import get_replier
from .models import Conversation, Message
from .phones import find_client

log = logging.getLogger(__name__)

DEBOUNCE = timedelta(seconds=20)  # wait for the client to finish typing: three quick messages, one reply
TAKEOVER = timedelta(hours=4)  # after a person replies, no automatic replies in that chat for this long
PAUSED_FOR = timedelta(days=30)  # "Pause AI" in a chat
STUCK = timedelta(minutes=5)
BUDGET = timedelta(minutes=3)  # process_pending stops starting new work after this (runs are 5 minutes apart)
# What Claude may answer on its own (and only when it is not sensitive and sure); the rest waits for a person.
AUTO_INTENTS = {"greeting", "hours_location", "thanks", "balance", "document_request", "order_status"}
UNKNOWN_CONTACT_INTENTS = {"greeting", "hours_location", "thanks"}  # numbers that are not a client's
INTENT_LABELS = {"price_question": "a price question", "negotiation": "a negotiation", "payment": "a payment",
                 "complaint": "a complaint", "new_work": "new work", "other": "something else"}
NEEDS_EYES = {"image": "a picture", "document": "a document", "audio": "a voice note", "video": "a video",
              "other": "something that is not text"}
STATUS_RANK = {Message.Status.SENT: 1, Message.Status.DELIVERED: 2, Message.Status.READ: 3}


def _when(timestamp):
    return datetime.fromtimestamp(timestamp, tz=UTC) if timestamp else timezone.now()


def _drop_ai_drafts(conversation):
    conversation.messages.filter(status=Message.Status.DRAFT, sent_by__isnull=True).delete()


# --- Receiving ---

@service
@transaction.atomic
def receive(payload):
    """Store a webhook's messages and status updates. A message WhatsApp sends twice is stored once.
    Returns {"conversations": [ids to draft a reply for], "media": [message ids to download]}."""
    incoming, statuses = whatsapp.parse(payload)
    conversations, media = [], []
    for m in incoming:
        if Message.objects.filter(external_id=m["id"]).exists():
            continue
        conv, created = Conversation.objects.select_for_update().get_or_create(
            channel="whatsapp", external_id=m["wa_id"], defaults={"profile_name": m["name"]})
        if created or conv.client_id is None:
            conv.client = find_client(m["wa_id"])
        if m["name"]:
            conv.profile_name = m["name"]
        when = _when(m["timestamp"])
        message = Message.objects.create(
            conversation=conv, direction=Message.Direction.IN, external_id=m["id"], kind=m["kind"], body=m["body"],
            media_id=m["media_id"], media_name=m["media_name"], status=Message.Status.RECEIVED, sent_at=when)
        _drop_ai_drafts(conv)  # an older draft no longer answers everything they said
        conv.last_inbound_at = max(filter(None, [conv.last_inbound_at, when]))
        conv.last_message_at = conv.last_inbound_at
        conv.status = Conversation.Status.NEEDS_REPLY
        conv.save()
        if message.media_id:
            media.append(message.pk)
        if conv.pk not in conversations:
            conversations.append(conv.pk)
    for s in statuses:
        message = Message.objects.filter(external_id=s["id"], direction=Message.Direction.OUT).first()
        if message is None:
            continue
        if s["status"] == "failed":
            message.status, message.error = Message.Status.FAILED, (s["error"] or "WhatsApp could not deliver it")[:255]
        elif STATUS_RANK.get(s["status"], 0) > STATUS_RANK.get(message.status, 0):
            message.status = s["status"]
        message.save(update_fields=["status", "error", "updated_at"])
    return {"conversations": conversations, "media": media}


@service
def download_media(message_id):
    """Fetch an incoming picture, document or voice note from WhatsApp into our storage."""
    message = Message.objects.get(pk=message_id)
    if message.media or not message.media_id:
        return message
    data, mime = whatsapp.download(message.media_id)
    name = message.media_name or f"{message.kind}-{message.pk}{mimetypes.guess_extension(mime.split(';')[0]) or ''}"
    message.media.save(name, ContentFile(data), save=False)
    message.save(update_fields=["media", "updated_at"])
    return message


# --- Drafting ---

def auto_send_check(conversation, draft, context, unanswered):
    """Why this draft may NOT go out on its own, or "" when it may. Plain rules, not the AI's judgement:
    the AI's own "sensitive" flag is one of them, never the only one."""
    if not settings.MESSAGING_AUTO_REPLY:
        return "Automatic replies are off"
    if conversation.ai_paused:
        return "A person is handling this chat"
    if not conversation.window_open:
        return "More than 24 hours since their last message"
    kinds = [NEEDS_EYES[m.kind] for m in unanswered if m.kind in NEEDS_EYES]
    if kinds:
        return f"They sent {kinds[0]}"
    if draft.sensitive:
        return f"Claude: {draft.reason}"[:255]
    if draft.confidence != "high":
        return "Claude is not sure of this reply"
    if draft.intent not in AUTO_INTENTS:
        return f"It is about {INTENT_LABELS.get(draft.intent, draft.intent)}"
    if conversation.client_id is None and draft.intent not in UNKNOWN_CONTACT_INTENTS:
        return "Unknown number: not on any client"
    unknown = ctx_module.unknown_amounts(draft.reply, context)
    if unknown:
        return "Mentions an amount not in the records: " + ", ".join(f"{a:,.0f}" for a in sorted(unknown))
    if draft.attach and draft.attach not in context.documents:
        return f"Wants to attach {draft.attach}, which is not one of this client's documents"
    return ""


def _prepare(conversation_id, force, now):
    """(conversation, latest incoming message, context) when a draft is due, else None."""
    conv = Conversation.objects.select_related("client").get(pk=conversation_id)
    latest = conv.messages.exclude(status=Message.Status.DRAFT).order_by("created_at", "pk").last()
    if latest is None or latest.direction != Message.Direction.IN:
        return None
    if not force:
        if conv.status == Conversation.Status.CLOSED or conv.messages.filter(status=Message.Status.DRAFT).exists():
            return None
        if (now or timezone.now()) - latest.created_at < DEBOUNCE:
            return None
    return conv, latest, ctx_module.build(conv)


@transaction.atomic
def _save_draft(conversation_id, latest, context, draft):
    """Store Claude's draft (unless the client wrote again meanwhile). Returns the message, or None."""
    conv = Conversation.objects.select_for_update().select_related("client").get(pk=conversation_id)
    newest = conv.messages.exclude(status=Message.Status.DRAFT).order_by("created_at", "pk").last()
    if newest.pk != latest.pk:
        return None  # they wrote again: the next run drafts a reply to everything
    _drop_ai_drafts(conv)
    previous = conv.messages.filter(direction=Message.Direction.OUT).exclude(status=Message.Status.DRAFT)
    previous = previous.order_by("created_at", "pk").last()
    unanswered = conv.messages.filter(direction=Message.Direction.IN, pk__gt=previous.pk if previous else 0)
    reason = auto_send_check(conv, draft, context, list(unanswered))
    document = context.documents.get(draft.attach) if draft.attach else None
    message = Message.objects.create(
        conversation=conv, direction=Message.Direction.OUT, kind=Message.Kind.TEXT, body=draft.reply.strip(),
        status=Message.Status.DRAFT, ai_intent=draft.intent, ai_sensitive=draft.sensitive,
        ai_reason=(reason or draft.reason)[:255], **_attachment(document))
    message.auto = not reason
    conv.status = Conversation.Status.WAITING
    conv.save(update_fields=["status", "updated_at"])
    return message


def _attachment(document):
    if isinstance(document, Invoice):
        return {"invoice": document}
    if isinstance(document, Quotation):
        return {"quotation": document}
    if isinstance(document, Receipt):
        return {"receipt": document}
    return {}


def _lock(conversation_id):
    return cache.add(f"inbox-drafting-{conversation_id}", 1, 180)


def _unlock(conversation_id):
    cache.delete(f"inbox-drafting-{conversation_id}")


def draft_reply(conversation_id, *, replier=None, force=False, now=None):
    """Claude drafts a reply to the latest messages; it goes out at once when every auto-send rule passes.
    `force`: a person asked for a (new) draft now. Returns the draft, or None when nothing was due."""
    replier = replier or get_replier()
    if replier is None or not _lock(conversation_id):
        if force and replier is None:
            raise ValidationError("No AI is set up: add ANTHROPIC_API_KEY to .env.")
        return None
    try:
        prepared = _prepare(conversation_id, force, now)
        if prepared is None:
            return None
        conv, latest, context = prepared
        draft = replier.draft(context.text)
        message = _save_draft(conversation_id, latest, context, draft)
    finally:
        _unlock(conversation_id)
    if message is not None and message.auto:
        _auto_send(message)
    return message


async def adraft_reply(conversation_id, *, replier=None, force=False):
    """draft_reply for async code: the AI call runs in its own thread, so the shared database thread that
    every view uses is never held for the half-minute Claude may take."""
    replier = replier or get_replier()
    if replier is None or not await sync_to_async(_lock)(conversation_id):
        if force and replier is None:
            raise ValidationError("No AI is set up: add ANTHROPIC_API_KEY to .env.")
        return None
    try:
        prepared = await sync_to_async(_prepare)(conversation_id, force, None)
        if prepared is None:
            return None
        conv, latest, context = prepared
        draft = await sync_to_async(replier.draft, thread_sensitive=False)(context.text)
        message = await sync_to_async(_save_draft)(conversation_id, latest, context, draft)
    finally:
        await sync_to_async(_unlock)(conversation_id)
    if message is not None and message.auto:
        await sync_to_async(_auto_send)(message)
    return message


def _auto_send(message):
    try:
        send.sync(message, None)
    except ValidationError as error:
        Message.objects.filter(pk=message.pk).update(ai_reason=f"Sending failed: {error.messages[0]}"[:255])


# --- Sending ---

def _pdf(document):
    from apps.documents.views import BUILDERS

    kind = {Invoice: "invoice", Quotation: "quotation", Receipt: "receipt"}[type(document)]
    name, data = BUILDERS[kind](document.pk)
    return f"{name}.pdf", data


@service
def send(message, by):
    """Send an outgoing message (a draft, or a failed one again). `by` None = sent automatically.
    A person sending pauses automatic replies in that chat for a while: they have taken over."""
    conv = Conversation.objects.get(pk=message.conversation_id)
    message.refresh_from_db()
    if message.status not in (Message.Status.DRAFT, Message.Status.FAILED):
        raise ValidationError("This message has already been sent.")
    if message.kind != Message.Kind.TEMPLATE and not conv.window_open:
        raise ValidationError("It is more than 24 hours since their last message, so WhatsApp only allows an "
                              "approved template. Choose one below.")
    if not message.body.strip() and not message.document:
        raise ValidationError("Write a message first.")
    claimed = Message.objects.filter(pk=message.pk, status__in=(Message.Status.DRAFT, Message.Status.FAILED)) \
        .update(status=Message.Status.SENDING, error="", sent_by=by, updated_at=timezone.now())
    if not claimed:
        raise ValidationError("This message is already being sent.")
    try:
        if message.document:
            filename, data = _pdf(message.document)
            if not message.media_name:
                message.media_name = filename
            wamid = whatsapp.send_document(conv.external_id, data, filename, caption=message.body.strip())
            message.kind = Message.Kind.DOCUMENT
        elif message.kind == Message.Kind.TEMPLATE:
            wamid = whatsapp.send_template(conv.external_id, message.template_name, message.template_language,
                                           message.template_params)
        else:
            wamid = whatsapp.send_text(conv.external_id, message.body.strip())
    except ValidationError as error:
        Message.objects.filter(pk=message.pk).update(status=Message.Status.FAILED, error=error.messages[0][:255])
        raise
    now = timezone.now()
    message.status, message.external_id, message.sent_at, message.sent_by, message.error = \
        Message.Status.SENT, wamid, now, by, ""
    message.save()
    conv.status = Conversation.Status.ANSWERED
    conv.last_message_at = now
    if by is not None:
        conv.ai_paused_until = max(filter(None, [conv.ai_paused_until, now + TAKEOVER]))
    conv.save(update_fields=["status", "last_message_at", "ai_paused_until", "updated_at"])
    return message


def _document_for(conversation, ref):
    """"invoice:12" -> that issued document, when it is this chat's client's."""
    if not ref:
        return None
    kind, _, pk = ref.partition(":")
    model = {"invoice": Invoice, "quotation": Quotation, "receipt": Receipt}.get(kind)
    if model is None or not pk.isdigit() or conversation.client_id is None:
        raise ValidationError("Choose one of this client's documents.")
    document = model.objects.filter(pk=pk, client_id=conversation.client_id).exclude(number="").first()
    if document is None or getattr(document, "status", "") in ("draft", "void"):
        raise ValidationError("Only this client's issued documents can be sent.")
    return document


@service
def reply(conversation, by, *, body, draft_id=None, document=""):
    """A person sends: Claude's draft as they edited it, or their own message, optionally with a PDF."""
    require_role(by, *EVERYONE)
    attachment = _document_for(conversation, document)
    with transaction.atomic():
        if draft_id:
            message = conversation.messages.filter(
                pk=draft_id, status__in=(Message.Status.DRAFT, Message.Status.FAILED)).first()
            if message is None:
                raise ValidationError("That draft is gone: the client wrote again. Check the new draft.")
            message.body = body
            if attachment is not None or document == "":
                message.invoice = message.quotation = message.receipt = None
                for key, value in _attachment(attachment).items():
                    setattr(message, key, value)
            message.save()
        else:
            message = Message.objects.create(conversation=conversation, direction=Message.Direction.OUT,
                                             kind=Message.Kind.TEXT, body=body, status=Message.Status.DRAFT,
                                             sent_by=by, **_attachment(attachment))
    return send.sync(message, by)


@service
def send_template(conversation, by, *, name, params):
    """An approved template: the only thing WhatsApp allows after the 24-hour window."""
    require_role(by, *EVERYONE)
    template = next((t for t in whatsapp.templates() if t["name"] == name), None)
    if template is None:
        raise ValidationError("Choose an approved template.")
    params = [p.strip() for p in params][: template["params"]]
    if len(params) < template["params"] or not all(params):
        raise ValidationError(f"This template needs {template['params']} value(s).")
    text = template["text"]
    for i, value in enumerate(params, start=1):
        text = text.replace(f"{{{{{i}}}}}", value)
    message = Message.objects.create(conversation=conversation, direction=Message.Direction.OUT,
                                     kind=Message.Kind.TEMPLATE, body=text, status=Message.Status.DRAFT, sent_by=by,
                                     template_name=name, template_language=template["language"], template_params=params)
    return send.sync(message, by)


@service
def discard_draft(message, by):
    require_role(by, *EVERYONE)
    if message.status != Message.Status.DRAFT:
        raise ValidationError("Only a draft can be discarded.")
    conv = message.conversation
    message.delete()
    if conv.status == Conversation.Status.WAITING:
        conv.status = Conversation.Status.NEEDS_REPLY
        conv.save(update_fields=["status", "updated_at"])


# --- The chat itself ---

@service
@transaction.atomic
def link_client(conversation, by, client):
    require_role(by, *EVERYONE)
    conversation.client = client
    conversation.save(update_fields=["client", "updated_at"])
    return conversation


@service
@transaction.atomic
def create_client(conversation, by, *, name):
    """A new client from an unknown number: the name typed, the WhatsApp number as phone."""
    require_role(by, *EVERYONE)
    name = name.strip()
    if not name:
        raise ValidationError("Give the client's name.")
    if Client.objects.filter(name__iexact=name).exists():
        raise ValidationError(f"There is already a client called {name}: link that one instead.")
    conversation.client = Client.objects.create(name=name, phone=f"+{conversation.external_id}",
                                                contact_person=conversation.profile_name if conversation.profile_name != name else "")
    conversation.save(update_fields=["client", "updated_at"])
    return conversation


@service
@transaction.atomic
def set_ai_paused(conversation, by, paused):
    require_role(by, *EVERYONE)
    conversation.ai_paused_until = timezone.now() + PAUSED_FOR if paused else None
    conversation.save(update_fields=["ai_paused_until", "updated_at"])
    return conversation


@service
@transaction.atomic
def set_closed(conversation, by, closed):
    """Close a chat that needs nothing more (it reopens when they write again)."""
    require_role(by, *EVERYONE)
    if closed:
        _drop_ai_drafts(conversation)
        conversation.status = Conversation.Status.CLOSED
    else:
        conversation.status = Conversation.Status.NEEDS_REPLY
    conversation.save(update_fields=["status", "updated_at"])
    return conversation


# --- The catch-up job (every few minutes) ---

def shared_media_storage():
    """Uploads go to Azure, which every service sees. Without it they land on this machine's own disk: fine for the
    web service, useless from a separate job service (e.g. a Railway cron service has its own disk)."""
    return bool(settings.AZURE_MEDIA_CONTAINER)


def process_pending(*, replier=None, now=None, budget=BUDGET, media=None):
    """What the webhook's own follow-up may have missed (a restart, an error): download media, mark sends that
    never finished, draft replies that are due. Safe to run while another copy runs. Returns counts.

    Stops starting new work after `budget`, so a run ends before the next one is due (Railway skips a run while
    the previous one is still going); what is left waits for the next run. `media`: download files here; by
    default only when uploads go to shared storage (see shared_media_storage)."""
    now = now or timezone.now()
    deadline = time.monotonic() + budget.total_seconds()
    done = {"media": 0, "drafts": 0, "stuck": 0, "errors": 0, "left": 0}
    media = shared_media_storage() if media is None else media
    pending_media = Message.objects.filter(direction=Message.Direction.IN, media="").exclude(media_id="") \
        .values_list("pk", flat=True)[:20] if media else []
    for pk in pending_media:
        if time.monotonic() > deadline:
            done["left"] += 1
            continue
        try:
            download_media.sync(pk)
            done["media"] += 1
        except Exception:  # noqa: BLE001 - one bad file must not stop the rest
            log.exception("inbox: media %s", pk)
            done["errors"] += 1
    done["stuck"] = Message.objects.filter(status=Message.Status.SENDING, updated_at__lt=now - STUCK).update(
        status=Message.Status.FAILED, error="Not confirmed by WhatsApp: check the chat before sending it again.")
    replier = replier or get_replier()
    if replier is not None:
        for pk in Conversation.objects.filter(status=Conversation.Status.NEEDS_REPLY).values_list("pk", flat=True)[:20]:
            if time.monotonic() > deadline:
                done["left"] += 1
                continue
            try:
                if draft_reply(pk, replier=replier, now=now):
                    done["drafts"] += 1
            except Exception:  # noqa: BLE001
                log.exception("inbox: draft for conversation %s", pk)
                done["errors"] += 1
    return done
