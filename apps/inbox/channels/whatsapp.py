"""WhatsApp Business Platform (Meta's Cloud API): sending, media, templates, and reading webhooks.
A channel (see channels/__init__.py). Sync (services run in worker threads). Tests replace `transport` with an
httpx2.MockTransport."""
import hashlib
import hmac
from datetime import timedelta

import httpx2
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError

transport = None  # tests: httpx2.MockTransport(handler)
TIMEOUT = 30.0
NAME = "whatsapp"
WEBHOOK_OBJECT = "whatsapp_business_account"
HAS_TEMPLATES = True
HUMAN_WINDOW = timedelta(hours=24)  # people and Claude alike; after it, only approved templates


def configured():
    return bool(settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID)


def _client():
    if not configured():
        raise ValidationError("WhatsApp is not set up: add WHATSAPP_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID to .env.")
    return httpx2.Client(base_url=f"https://graph.facebook.com/{settings.META_GRAPH_VERSION}/", timeout=TIMEOUT,
                         headers={"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"}, transport=transport)


def _call(method, path, **kwargs):
    try:
        with _client() as client:
            response = client.request(method, path, **kwargs)
    except httpx2.TimeoutException:
        raise ValidationError("WhatsApp did not answer in time. Try again.")
    except httpx2.HTTPError:
        raise ValidationError("Could not reach WhatsApp. Check the internet connection.")
    if response.is_error:
        try:
            error = response.json().get("error", {})
            detail = error.get("error_data", {}).get("details") or error.get("message") or response.text[:200]
        except ValueError:
            detail = response.text[:200]
        raise ValidationError(f"WhatsApp refused it: {detail}")
    return response


def _send(payload):
    """POST a message; returns WhatsApp's message id (wamid)."""
    body = {"messaging_product": "whatsapp", "recipient_type": "individual", **payload}
    return _call("POST", f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages", json=body).json()["messages"][0]["id"]


def send_text(conversation, text, *, human=False):
    return _send({"to": conversation.external_id, "type": "text", "text": {"body": text, "preview_url": False}})


def send_document(conversation, document, caption="", *, human=False):
    """One of our PDFs, uploaded to WhatsApp and sent as a document."""
    from . import document_pdf

    filename, data = document_pdf(document)
    media_id = upload(data, "application/pdf", filename)
    payload = {"id": media_id, "filename": filename, **({"caption": caption} if caption else {})}
    return _send({"to": conversation.external_id, "type": "document", "document": payload}), filename


def send_template(conversation, name, language, params):
    to = conversation.external_id
    template = {"name": name, "language": {"code": language}}
    if params:
        template["components"] = [{"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}]
    return _send({"to": to, "type": "template", "template": template})


def upload(data, mime, filename):
    response = _call("POST", f"{settings.WHATSAPP_PHONE_NUMBER_ID}/media", data={"messaging_product": "whatsapp"},
                     files={"file": (filename, data, mime)})
    return response.json()["id"]


def download(media_id):
    """(bytes, mime type) of a media id from an incoming message. The URL WhatsApp gives needs the token too."""
    info = _call("GET", media_id).json()
    return _call("GET", info["url"]).content, info.get("mime_type", "")


def templates():
    """Approved message templates [{name, language, text, params}], cached for 10 minutes. Templates are made
    and approved in Meta's WhatsApp Manager; outside the 24-hour window only these may be sent."""
    if not settings.WHATSAPP_BUSINESS_ACCOUNT_ID:
        return []
    found = cache.get("inbox-wa-templates")
    if found is None:
        rows = _call("GET", f"{settings.WHATSAPP_BUSINESS_ACCOUNT_ID}/message_templates",
                     params={"limit": 100, "fields": "name,language,status,components"}).json().get("data", [])
        found = []
        for row in rows:
            if row.get("status") != "APPROVED":
                continue
            text = next((c.get("text", "") for c in row.get("components", []) if c.get("type") == "BODY"), "")
            found.append({"name": row["name"], "language": row["language"], "text": text,
                          "params": text.count("{{")})
        cache.set("inbox-wa-templates", found, 600)
    return found


# --- Webhooks ---

def signature_ok(body, header):
    """Meta signs each webhook with the app secret: X-Hub-Signature-256: sha256=<hex>."""
    return signed_with(settings.META_APP_SECRET, body, header)


def signed_with(secret, body, header):
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


MEDIA = {"image", "document", "audio", "video", "sticker"}


def _content(message):
    """(kind, text, media id, file name) of one incoming message."""
    kind = message.get("type", "")
    if kind == "text":
        return "text", message["text"].get("body", ""), "", ""
    if kind in MEDIA:
        media = message.get(kind, {})
        return ("image" if kind == "sticker" else kind), media.get("caption", ""), media.get("id", ""), media.get("filename", "")
    if kind == "button":
        return "text", message.get("button", {}).get("text", ""), "", ""
    if kind == "interactive":
        reply = message.get("interactive", {})
        reply = reply.get(reply.get("type", ""), {})
        return "text", reply.get("title", ""), "", ""
    if kind == "location":
        loc = message.get("location", {})
        return "other", f"[Location] {loc.get('name', '')} {loc.get('address', '')} ({loc.get('latitude')}, {loc.get('longitude')})".strip(), "", ""
    if kind == "reaction":
        return "other", f"[Reacted {message.get('reaction', {}).get('emoji', '')}]", "", ""
    return "other", f"[{kind or 'Unsupported'} message]", "", ""


def parse(payload):
    """A webhook's messages and status updates, for our number only:
    messages: [{contact, name, id, timestamp (seconds), kind, body, media_id, media_name, direction}]
    statuses: [{id, status, timestamp, error}]"""
    messages, statuses = [], []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            if change.get("field") != "messages":
                continue
            number_id = value.get("metadata", {}).get("phone_number_id")
            if settings.WHATSAPP_PHONE_NUMBER_ID and number_id and number_id != settings.WHATSAPP_PHONE_NUMBER_ID:
                continue
            names = {c.get("wa_id"): c.get("profile", {}).get("name", "") for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                kind, body, media_id, media_name = _content(m)
                messages.append({"contact": m["from"], "name": names.get(m["from"], ""), "id": m["id"],
                                 "timestamp": int(m.get("timestamp", 0)), "kind": kind, "body": body,
                                 "media_id": media_id, "media_name": media_name, "direction": "in"})
            for s in value.get("statuses", []):
                errors = s.get("errors") or [{}]
                error = errors[0].get("error_data", {}).get("details") or errors[0].get("message") or errors[0].get("title", "")
                statuses.append({"id": s["id"], "status": s.get("status", ""), "timestamp": int(s.get("timestamp", 0)),
                                 "error": error})
    return messages, statuses


def profile(contact):
    """WhatsApp gives the name in every webhook; nothing to fetch."""
    return None


def can_reply(conversation, *, human):
    return conversation.window_open
