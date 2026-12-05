from django.conf import settings
from django.db import models

from apps.core.models import TimeStampedModel


class Message(TimeStampedModel):
    """One message in or out. Outgoing replies start as drafts (Claude's) until sent by a person or, when
    every auto-send check passes, by the system. Never deleted once sent; a discarded draft is deleted."""

    class Direction(models.TextChoices):
        IN = "in", "In"
        OUT = "out", "Out"

    class Kind(models.TextChoices):
        TEXT = "text", "Text"
        IMAGE = "image", "Image"
        DOCUMENT = "document", "Document"
        AUDIO = "audio", "Voice note"
        VIDEO = "video", "Video"
        TEMPLATE = "template", "Template"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        RECEIVED = "received", "Received"
        DRAFT = "draft", "Draft"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        DELIVERED = "delivered", "Delivered"
        READ = "read", "Read"
        FAILED = "failed", "Failed"

    conversation = models.ForeignKey("inbox.Conversation", on_delete=models.CASCADE, related_name="messages")
    direction = models.CharField(max_length=3, choices=Direction.choices)
    external_id = models.CharField(max_length=120, null=True, blank=True, unique=True,
                                   help_text="WhatsApp's message id (wamid); a webhook delivered twice is stored once")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.TEXT)
    body = models.TextField(blank=True)
    media_id = models.CharField(max_length=120, blank=True, help_text="WhatsApp's id, to download it")
    media = models.FileField(upload_to="inbox/%Y/%m/", blank=True)
    media_name = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices)
    error = models.CharField(max_length=255, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True, help_text="When it was received or sent")
    sent_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="+", help_text="Empty on an outgoing message: sent automatically")
    from_app = models.BooleanField(default=False, help_text="Sent from the phone app, outside Dakdot (an echo)")
    # An approved template (the only thing allowed after the 24-hour window)
    template_name = models.CharField(max_length=120, blank=True)
    template_language = models.CharField(max_length=15, blank=True)
    template_params = models.JSONField(default=list, blank=True)
    # Claude's draft
    ai_intent = models.CharField(max_length=30, blank=True)
    ai_sensitive = models.BooleanField(default=False)
    ai_reason = models.CharField(max_length=255, blank=True, help_text="Why it waits for a person")
    # A PDF sent with the message (one of these)
    invoice = models.ForeignKey("billing.Invoice", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    quotation = models.ForeignKey("billing.Quotation", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    receipt = models.ForeignKey("billing.Receipt", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ("created_at", "pk")
        indexes = (models.Index(fields=("status", "direction")),)

    def __str__(self):
        return f"{self.get_direction_display()} {self.get_kind_display()}: {self.body[:40]}"

    @property
    def document(self):
        return self.invoice or self.quotation or self.receipt

    @property
    def document_ref(self):
        """"invoice:12": how forms name the attached document."""
        for kind in ("invoice", "quotation", "receipt"):
            if getattr(self, f"{kind}_id"):
                return f"{kind}:{getattr(self, f'{kind}_id')}"
        return ""

    @property
    def is_draft(self):
        return self.status == self.Status.DRAFT

    @property
    def by_ai(self):
        return self.direction == self.Direction.OUT and self.sent_by_id is None and not self.from_app
