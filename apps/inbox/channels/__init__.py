"""Messaging channels. Each module has the same functions, so the inbox's services never care which it is:

    NAME, WEBHOOK_OBJECT, HAS_TEMPLATES, HUMAN_WINDOW
    configured()                                  the settings / connection it needs are there
    signature_ok(body, header)                    the webhook really comes from Meta
    parse(payload) -> (messages, statuses)        messages: [{contact, name, id, timestamp, kind, body,
                                                  media_id, media_name, direction ("in" / "out" = an echo of a
                                                  message sent outside Dakdot), deleted?}]
    send_text(conversation, text, human=)         -> the message id
    send_document(conversation, document, caption, human=) -> (message id, file name)
    download(media_id) -> (bytes, mime type)
    profile(contact) -> name or None              a name to show when the webhook gives none
    can_reply(conversation, human=)               may a message go out now (people may get a longer window)
"""
from . import instagram, whatsapp

CHANNELS = {whatsapp.NAME: whatsapp, instagram.NAME: instagram}


def get(name):
    return CHANNELS[name]


def for_payload(payload):
    """The channel a webhook is for, from its "object" (None when it is not one of ours)."""
    found = payload.get("object") if isinstance(payload, dict) else None
    return next((c for c in CHANNELS.values() if c.WEBHOOK_OBJECT == found), None)


def document_pdf(document):
    """(file name, PDF bytes) of an issued invoice, quotation or receipt."""
    from apps.billing.models import Invoice, Quotation, Receipt
    from apps.documents.views import BUILDERS

    kind = {Invoice: "invoice", Quotation: "quotation", Receipt: "receipt"}[type(document)]
    name, data = BUILDERS[kind](document.pk)
    return f"{name}.pdf", data


def document_kind(document):
    from apps.billing.models import Invoice, Quotation, Receipt

    return {Invoice: "invoice", Quotation: "quotation", Receipt: "receipt"}[type(document)]
