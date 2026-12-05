"""Publishing to Instagram (Instagram API with Instagram Login): a media container per picture, a carousel
container for several, wait until Instagram has fetched them, then publish. Pictures are fetched by Instagram
from short-lived Dakdot links (apps/core/sharing.py), so SITE_URL must be Dakdot's public https address.

UNVERIFIED like apps/inbox/channels/instagram.py: endpoints and fields from memory, to confirm on the first live
post. The connection, token and HTTP calls are that module's."""
import time

from django.core.exceptions import ValidationError

from apps.inbox.channels.instagram import _call, _token

POLL_SECONDS = 2.0  # tests set 0
POLL_TRIES = 30


def _container(params):
    return _call("POST", "me/media", token=_token(), data=params).json()["id"]


def _wait(container_id):
    """Instagram downloads the picture before a container can be published. (confirm status values)"""
    for _ in range(POLL_TRIES):
        status = _call("GET", container_id, token=_token(), params={"fields": "status_code,status"}).json()
        code = status.get("status_code", "FINISHED")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            raise ValidationError(f"Instagram could not take the picture ({status.get('status') or code}). Check that "
                                  "SITE_URL is Dakdot's public https address.")
        time.sleep(POLL_SECONDS)
    raise ValidationError("Instagram is still processing the picture. Try publishing again in a minute.")


def publish(image_urls, caption, alt_text=""):
    """Publish one picture or a carousel; returns (media id, permalink). (confirm)"""
    if len(image_urls) == 1:
        params = {"image_url": image_urls[0], "caption": caption}
        if alt_text:
            params["alt_text"] = alt_text
        container = _container(params)
    else:
        children = []
        for url in image_urls:
            child = _container({"image_url": url, "is_carousel_item": "true"})
            _wait(child)
            children.append(child)
        container = _container({"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption})
    _wait(container)
    media_id = _call("POST", "me/media_publish", token=_token(), data={"creation_id": container}).json()["id"]
    try:
        permalink = _call("GET", media_id, token=_token(), params={"fields": "permalink"}).json().get("permalink", "")
    except ValidationError:
        permalink = ""  # published anyway; the link is a nicety
    return media_id, permalink


def publishing_limit():
    """(used, allowed) API-published posts in the last 24 hours, or None when Instagram doesn't say. (confirm)"""
    data = _call("GET", "me/content_publishing_limit", token=_token(),
                 params={"fields": "quota_usage,config"}).json().get("data", [{}])
    row = data[0] if data else {}
    total = (row.get("config") or {}).get("quota_total")
    return (row.get("quota_usage", 0), total) if total else None
