"""Meta calls this for every WhatsApp message and delivery update. Public (Meta has no session) and CSRF-exempt;
trusted only through the X-Hub-Signature-256 signature made with the app secret."""
import asyncio
import hmac
import json
import logging

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, HttpResponseNotAllowed
from django.views.decorators.csrf import csrf_exempt

from .. import services, whatsapp

log = logging.getLogger(__name__)
_tasks = set()  # keep a reference, or the event loop may drop a running task


@csrf_exempt
async def meta(request):
    if request.method == "GET":  # the one-time check when the webhook is set up in Meta's app dashboard
        token = settings.META_WEBHOOK_VERIFY_TOKEN
        if request.GET.get("hub.mode") == "subscribe" and token and hmac.compare_digest(
                request.GET.get("hub.verify_token", ""), token):
            return HttpResponse(request.GET.get("hub.challenge", ""), content_type="text/plain")
        return HttpResponseForbidden("Wrong verify token")
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    body = request.body
    if not whatsapp.signature_ok(body, request.headers.get("X-Hub-Signature-256", "")):
        return HttpResponseForbidden("Bad signature")
    try:
        payload = json.loads(body)
    except ValueError:
        return HttpResponseBadRequest("Not JSON")
    result = await services.receive(payload)
    if settings.INBOX_BACKGROUND_TASKS and (result["media"] or result["conversations"]):
        task = asyncio.create_task(follow_up(result))  # answer Meta now; it retries anything slower than ~10 s
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return HttpResponse("ok")


async def follow_up(result):
    """After answering Meta: fetch media, wait for the client to finish typing, then draft (and maybe send).
    `manage.py process_inbox` does the same every few minutes for anything this misses."""
    for pk in result["media"]:
        try:
            await services.download_media(pk)
        except Exception:  # noqa: BLE001
            log.exception("inbox: media %s", pk)
    await asyncio.sleep(services.DEBOUNCE.total_seconds() + 1)
    for pk in result["conversations"]:
        try:
            await services.adraft_reply(pk)
        except Exception:  # noqa: BLE001
            log.exception("inbox: draft for conversation %s", pk)
