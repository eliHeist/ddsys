from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone
from simple_history.models import HistoricalRecords

from apps.core.models import TimeStampedModel

WINDOW = timedelta(hours=24)  # WhatsApp: free replies only within 24 hours of the client's last message


class Channel(models.TextChoices):
    WHATSAPP = "whatsapp", "WhatsApp"
    INSTAGRAM = "instagram", "Instagram"


class Conversation(TimeStampedModel):
    """One person on one channel: a WhatsApp number or an Instagram user. Linked to a client when it is theirs."""

    class Status(models.TextChoices):
        NEEDS_REPLY = "needs_reply", "Needs a reply"
        WAITING = "waiting", "Draft waiting"
        ANSWERED = "answered", "Answered"
        CLOSED = "closed", "Closed"

    ATTENTION = (Status.NEEDS_REPLY, Status.WAITING)

    channel = models.CharField(max_length=15, choices=Channel.choices, default=Channel.WHATSAPP)
    external_id = models.CharField(max_length=40, help_text="WhatsApp: the number in international form, digits only. "
                                                            "Instagram: their Instagram-scoped id")
    profile_name = models.CharField(max_length=120, blank=True, help_text="WhatsApp: their name. Instagram: @username")
    client = models.ForeignKey("clients.Client", null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="conversations")
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.NEEDS_REPLY)
    last_inbound_at = models.DateTimeField(null=True, blank=True)
    last_message_at = models.DateTimeField(null=True, blank=True)
    ai_paused_until = models.DateTimeField(null=True, blank=True,
                                           help_text="No automatic replies until then (a person took over)")
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")

    history = HistoricalRecords(excluded_fields=["last_inbound_at", "last_message_at"])

    class Meta:
        ordering = ("-last_message_at",)
        constraints = (models.UniqueConstraint(fields=("channel", "external_id"), name="conversation_unique_contact"),)

    def __str__(self):
        return self.name

    @property
    def name(self):
        return self.client.name if self.client_id else (self.profile_name or f"+{self.external_id}")

    @property
    def window_open(self):
        return bool(self.last_inbound_at) and timezone.now() - self.last_inbound_at < WINDOW

    @property
    def window_closes_at(self):
        return self.last_inbound_at + WINDOW if self.last_inbound_at else None

    @property
    def ai_paused(self):
        return bool(self.ai_paused_until) and self.ai_paused_until > timezone.now()
