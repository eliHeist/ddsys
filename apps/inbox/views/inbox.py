import hashlib

from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse
from django.urls import reverse

from apps.clients.models import Client
from apps.core.http import arender, paginate, service_errors, staff_required, toast

from .. import channels, selectors, services
from ..channels import whatsapp
from ..ai.replier import get_replier
from ..models import Message
from ..phones import pretty


async def _list_context(request):
    tab, q, channel = request.GET.get("status", ""), request.GET.get("q", "").strip(), request.GET.get("channel", "")
    page_obj = await paginate(selectors.conversations(tab, q, channel), request, per_page=30)
    return {"page_obj": page_obj, "status": tab, "q": q, "tabs": selectors.TABS, "channel_filter": channel,
            "channel_choices": [("", "All")] + [(c.NAME, c.NAME.title() if c.NAME != "whatsapp" else "WhatsApp")
                                                for c in channels.CHANNELS.values()]}


async def _thread_context(request, conv):
    chat, draft = await selectors.thread(conv)
    templates = []
    channel = channels.get(conv.channel)
    if channel.HAS_TEMPLATES and not conv.window_open and whatsapp.configured():
        try:
            templates = await sync_to_async(whatsapp.templates)()
        except Exception:  # noqa: BLE001 - the page still works without them
            templates = []
    for t in templates:
        t["param_range"] = range(1, t["params"] + 1)
    signature = hashlib.sha1(repr([(m.pk, m.status, bool(m.media)) for m in chat]).encode()).hexdigest()[:12]
    return {"conv": conv, "chat": chat, "draft": draft, "number": pretty(conv.external_id),
            "draft_document": draft.document_ref if draft else "", "signature": signature,
            "panel": await selectors.client_panel(conv.client), "templates": templates,
            "clients": await selectors.client_choices() if conv.client_id is None else [],
            "ai": get_replier() is not None, "channel": channel,
            "can_reply": channel.can_reply(conv, human=True)}


@staff_required()
async def inbox(request, pk=None):
    """The inbox: chats on the left, the open chat on the right."""
    request.nav_url = reverse("inbox:inbox")
    context = await _list_context(request)
    if request.headers.get("HX-Target") == "conversation-list":
        return await arender(request, "inbox/partials/_conversation_list.html", context)
    if pk is not None:
        conv = await selectors.conversation(pk)
        context.update(await _thread_context(request, conv))
    context["configured"] = await sync_to_async(lambda: any(c.configured() for c in channels.CHANNELS.values()))()
    return await arender(request, "inbox/inbox.html", context)


@staff_required()
async def messages(request, pk):
    """Polled every few seconds: the messages, and the draft box only when a different draft has arrived."""
    conv = await selectors.conversation(pk)
    context = await _thread_context(request, conv)
    shown = request.GET.get("draft", "")
    context["swap_draft"] = shown != str(context["draft"].pk if context["draft"] else "")
    if not context["swap_draft"] and request.GET.get("seen") == context["signature"]:
        return HttpResponse(status=204)  # nothing new: htmx leaves the page alone
    return await arender(request, "inbox/partials/_messages_poll.html", context)


async def _thread(request, conv, message=None):
    conv = await selectors.conversation(conv.pk)
    return await arender(request, "inbox/partials/_thread.html", await _thread_context(request, conv),
                         headers=toast(message) if message else None)


def _action(view):
    """POST-only chat actions: staff, the chat loaded, service errors shown in #form-errors."""
    @staff_required()
    @service_errors
    async def wrapper(request, pk, *args, **kwargs):
        if request.method != "POST":
            raise Http404
        conv = await selectors.conversation(pk)
        return await view(request, conv, *args, **kwargs)
    wrapper.__name__ = view.__name__
    return wrapper


@_action
async def send_reply(request, conv):
    draft_id = request.POST.get("draft") or None
    await services.reply(conv, request.actor, body=request.POST.get("body", "").strip(), draft_id=draft_id,
                         document=request.POST.get("document", ""))
    return await _thread(request, conv, "Sent")


@_action
async def send_template(request, conv):
    await services.send_template(conv, request.actor, name=request.POST.get("template", ""),
                                 params=request.POST.getlist("param"))
    return await _thread(request, conv, "Template sent")


@_action
async def discard(request, conv, message_pk):
    message = await Message.objects.select_related("conversation").aget(pk=message_pk, conversation=conv)
    await services.discard_draft(message, request.actor)
    return await _thread(request, conv)


@_action
async def redraft(request, conv):
    await services.adraft_reply(conv.pk, force=True)
    return await _thread(request, conv)


@_action
async def link(request, conv):
    client_id = request.POST.get("client", "")
    if not client_id.isdigit():
        raise ValidationError("Choose a client.")
    client = await Client.objects.aget(pk=client_id)
    await services.link_client(conv, request.actor, client)
    return await _thread(request, conv, f"Linked to {client.name}")


@_action
async def new_client(request, conv):
    await services.create_client(conv, request.actor, name=request.POST.get("name", ""))
    return await _thread(request, conv, "Client created")


@_action
async def pause(request, conv):
    await services.set_ai_paused(conv, request.actor, request.POST.get("paused") == "1")
    return await _thread(request, conv)


@_action
async def close(request, conv):
    await services.set_closed(conv, request.actor, request.POST.get("closed") == "1")
    return await _thread(request, conv)
