"""Instagram DMs through the Instagram API with Instagram Login (no Facebook Page needed). A channel, see
channels/__init__.py. The account is connected with Admin > Integrations > Instagram > Connect (OAuth); its token
is stored encrypted in core.ConnectedAccount and refreshed before it expires (60 days).

UNVERIFIED: written while Meta's developer docs could not be reached. Every Meta endpoint, field and limit here is
from memory of the API as of 2024-2025 and must be confirmed on the first live test; they are all in this file.
Tests replace `transport` with an httpx2.MockTransport."""
from datetime import timedelta
from urllib.parse import urlencode

import httpx2
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils import timezone

from .whatsapp import signed_with

transport = None  # tests: httpx2.MockTransport(handler)
TIMEOUT = 30.0
NAME = "instagram"
WEBHOOK_OBJECT = "instagram"
HAS_TEMPLATES = False
SCOPES = ["instagram_business_basic", "instagram_business_manage_messages", "instagram_business_content_publish"]
REFRESH_WHEN = timedelta(days=10)  # refresh the 60-day token when fewer days than this are left
SENT_MEMORY = 3600  # seconds: ids of messages we sent, so their echoes aren't stored twice

GRAPH = "https://graph.instagram.com"  # (confirm)
OAUTH_AUTHORIZE = "https://www.instagram.com/oauth/authorize"  # (confirm)
OAUTH_TOKEN = "https://api.instagram.com/oauth/access_token"  # (confirm)


# --- The connected account ---

def account():
    from apps.core.models import ConnectedAccount

    return ConnectedAccount.objects.filter(provider=ConnectedAccount.Provider.INSTAGRAM).first()


def app_configured():
    return bool(settings.INSTAGRAM_APP_ID and settings.INSTAGRAM_APP_SECRET)


def configured():
    return app_configured() and account() is not None


def _http():
    return httpx2.Client(timeout=TIMEOUT, transport=transport)


def _call(method, url, *, token=None, **kwargs):
    """A request to Instagram; errors become ValidationError with Meta's message."""
    if not url.startswith("http"):
        url = f"{GRAPH}/{settings.META_GRAPH_VERSION}/{url}"
    if token:
        kwargs.setdefault("params", {})["access_token"] = token
    try:
        with _http() as client:
            response = client.request(method, url, **kwargs)
    except httpx2.TimeoutException:
        raise ValidationError("Instagram did not answer in time. Try again.")
    except httpx2.HTTPError:
        raise ValidationError("Could not reach Instagram. Check the internet connection.")
    if response.is_error:
        try:
            body = response.json()
            error = body.get("error", {})
            detail = (error.get("error_user_msg") or error.get("message") or body.get("error_message")
                      or response.text[:200]) if isinstance(error, dict) else str(error)
        except ValueError:
            detail = response.text[:200]
        raise ValidationError(f"Instagram refused it: {detail}")
    return response


def _token():
    acct = account()
    if acct is None:
        raise ValidationError("Instagram is not connected: Admin › Integrations › Instagram › Connect.")
    return acct.token


def authorize_url(redirect_uri, state):
    """Where the Connect button sends an admin to sign in to Dakdot's Instagram and allow access. (confirm)"""
    return OAUTH_AUTHORIZE + "?" + urlencode({
        "client_id": settings.INSTAGRAM_APP_ID, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": ",".join(SCOPES), "state": state, "enable_fb_login": 0, "force_reauth": 1})


def connect(code, redirect_uri, by):
    """Finish the sign-in: code -> short-lived token -> long-lived token (60 days); save the account and subscribe
    it to message webhooks. (confirm)"""
    from apps.core.models import ConnectedAccount

    short = _call("POST", OAUTH_TOKEN, data={
        "client_id": settings.INSTAGRAM_APP_ID, "client_secret": settings.INSTAGRAM_APP_SECRET,
        "grant_type": "authorization_code", "redirect_uri": redirect_uri, "code": code}).json()
    if isinstance(short.get("data"), list):  # newer answers wrap it: {"data": [{access_token, user_id, ...}]}
        short = short["data"][0]
    long = _call("GET", f"{GRAPH}/access_token", params={
        "grant_type": "ig_exchange_token", "client_secret": settings.INSTAGRAM_APP_SECRET,
        "access_token": short["access_token"]}).json()
    token = long["access_token"]
    me = _call("GET", "me", token=token, params={"fields": "user_id,username"}).json()
    acct, _ = ConnectedAccount.objects.get_or_create(
        provider=ConnectedAccount.Provider.INSTAGRAM,
        defaults={"account_id": str(me.get("user_id") or me.get("id")), "encrypted_token": ""})
    acct.account_id = str(me.get("user_id") or me.get("id"))
    acct.username = me.get("username", "")
    acct.token = token
    acct.expires_at = timezone.now() + timedelta(seconds=int(long.get("expires_in", 60 * 86400)))
    acct.refreshed_at, acct.last_error, acct.connected_by = timezone.now(), "", by
    try:
        _call("POST", "me/subscribed_apps", token=token, params={"subscribed_fields": "messages"})
    except ValidationError as error:
        acct.last_error = f"Connected, but message webhooks could not be switched on: {error.messages[0]}"[:255]
    acct.save()
    return acct


def refresh_if_due():
    """Swap the token for a fresh 60-day one when it gets close to expiring (run by the catch-up job). (confirm)"""
    acct = account()
    if acct is None or not acct.expires_at or acct.expires_at - timezone.now() > REFRESH_WHEN:
        return None
    if acct.refreshed_at and timezone.now() - acct.refreshed_at < timedelta(days=1):
        return None  # Instagram only refreshes a token that is at least a day old
    try:
        fresh = _call("GET", f"{GRAPH}/refresh_access_token",
                      params={"grant_type": "ig_refresh_token", "access_token": acct.token}).json()
    except ValidationError as error:
        acct.last_error = f"Refreshing the token failed: {error.messages[0]}"[:255]
        acct.save(update_fields=["last_error", "updated_at"])
        return acct
    acct.token = fresh["access_token"]
    acct.expires_at = timezone.now() + timedelta(seconds=int(fresh.get("expires_in", 60 * 86400)))
    acct.refreshed_at, acct.last_error = timezone.now(), ""
    acct.save()
    return acct


def me():
    """The connected account as Instagram sees it (Integrations > Test connection)."""
    return _call("GET", "me", token=_token(), params={"fields": "user_id,username,name,account_type"}).json()


# --- Webhooks ---

def signature_ok(body, header):
    """Instagram Login apps sign webhooks with the Instagram app secret. (confirm)"""
    return signed_with(settings.INSTAGRAM_APP_SECRET, body, header)


ATTACHMENT_KINDS = {"image": "image", "video": "video", "audio": "audio", "file": "document"}
SHARED = {"share": "shared a post", "ig_reel": "shared a reel", "reel": "shared a reel",
          "story_mention": "mentioned you in their story", "ig_post": "shared a post"}


def parse(payload):
    """A webhook's DMs: entry[].messaging[] with sender, recipient, timestamp (ms) and message. Messages sent
    from the account itself (the phone app, or us) come back as echoes (is_echo). (confirm)"""
    messages = []
    for entry in payload.get("entry", []):
        ours = str(entry.get("id", ""))
        for event in entry.get("messaging", []):
            message = event.get("message")
            if not message or not message.get("mid"):
                continue  # read receipts, reactions, postbacks: not stored
            sender, recipient = str(event.get("sender", {}).get("id", "")), str(event.get("recipient", {}).get("id", ""))
            echo = bool(message.get("is_echo")) or (ours and sender == ours)
            kind, body, media, name = "text", message.get("text", ""), "", ""
            for attachment in message.get("attachments") or []:
                kind_in = attachment.get("type", "")
                url = (attachment.get("payload") or {}).get("url", "")
                if kind_in in ATTACHMENT_KINDS and url:
                    kind, media = ATTACHMENT_KINDS[kind_in], url
                else:
                    kind, body = "other", (body + f" [{SHARED.get(kind_in, kind_in or 'attachment')}]").strip()
                    if url:
                        body += f" {url}"
                break  # one attachment per message is what Dakdot keeps
            messages.append({"contact": recipient if echo else sender, "name": name, "id": message["mid"],
                             "timestamp": int(event.get("timestamp", 0)) // 1000, "kind": kind, "body": body,
                             "media_id": media, "media_name": "", "direction": "out" if echo else "in",
                             "deleted": bool(message.get("is_deleted"))})
    return messages, []


# --- Sending ---

def _remember(mid):
    cache.set(f"inbox-sent:{mid}", 1, SENT_MEMORY)


def was_sent_by_us(mid):
    return bool(cache.get(f"inbox-sent:{mid}"))


def _send(conversation, message, human):
    body = {"recipient": {"id": conversation.external_id}, "message": message}
    if not conversation.window_open and human and settings.INSTAGRAM_HUMAN_AGENT:
        body.update({"messaging_type": "MESSAGE_TAG", "tag": "HUMAN_AGENT"})  # people only, up to 7 days (confirm)
    mid = _call("POST", "me/messages", token=_token(), json=body).json().get("message_id", "")
    _remember(mid)
    return mid


def send_text(conversation, text, *, human=False):
    return _send(conversation, {"text": text}, human)


def send_document(conversation, document, caption="", *, human=False):
    """A PDF as a file attachment Instagram fetches from a short-lived Dakdot link; the caption goes first as its own
    message (attachments carry no text). (confirm that Instagram accepts PDF files)"""
    from apps.core.sharing import document_url

    from . import document_pdf

    filename = document_pdf(document)[0]
    if caption:
        send_text(conversation, caption, human=human)
    mid = _send(conversation, {"attachment": {"type": "file", "payload": {"url": document_url(document)}}}, human)
    return mid, filename


def download(url):
    """Attachment URLs are public CDN links that expire: fetched without the token."""
    try:
        with _http() as client:
            response = client.get(url, follow_redirects=True)
    except httpx2.HTTPError:
        raise ValidationError("Could not download the file from Instagram.")
    if response.is_error:
        raise ValidationError("Instagram's link to the file no longer works.")
    return response.content, response.headers.get("content-type", "")


def profile(contact):
    """The sender's @username, to show and to match a client. (confirm)"""
    data = _call("GET", contact, token=_token(), params={"fields": "username,name"}).json()
    return data.get("username") or data.get("name")


def can_reply(conversation, *, human):
    """24 hours after their last message; people up to 7 days with the human agent tag, when Meta approved it."""
    if conversation.window_open:
        return True
    if human and settings.INSTAGRAM_HUMAN_AGENT and conversation.last_inbound_at:
        return timezone.now() - conversation.last_inbound_at < timedelta(days=7)
    return False
