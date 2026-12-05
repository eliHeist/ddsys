"""Short-lived public links to files Dakdot chooses to share, for services that fetch a file by URL (Instagram
fetches post pictures and DM attachments this way). Each link is signed with SECRET_KEY, names one file and stops
working after `MAX_AGE`; nothing else is reachable through it."""
from django.conf import settings
from django.core import signing
from django.urls import reverse

MAX_AGE = 3600  # seconds
SALT = "dakdot.shared-file"


def _url(payload):
    return settings.SITE_URL + reverse("core:shared-file", args=[signing.dumps(payload, salt=SALT, compress=True)])


def document_url(document):
    """A link to an issued invoice, quotation or receipt's PDF (made when fetched)."""
    from apps.inbox.channels import document_kind

    return _url({"doc": [document_kind(document), document.pk]})


def file_url(name):
    """A link to a stored upload (e.g. a post's picture), by its storage name."""
    return _url({"file": name})


def load(token):
    """The payload, or None when the link is wrong or too old."""
    try:
        return signing.loads(token, salt=SALT, max_age=MAX_AGE)
    except signing.BadSignature:
        return None
