from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core import crypto

from .base_models import TimeStampedModel


class ConnectedAccount(TimeStampedModel):
    """An outside account Dakdot acts as, connected with a sign-in button (OAuth), e.g. Dakdot's Instagram.
    Its token changes when refreshed, so it lives here (encrypted with SECRETS_KEY), not in .env."""

    class Provider(models.TextChoices):
        INSTAGRAM = "instagram", "Instagram"

    provider = models.CharField(max_length=20, choices=Provider.choices, unique=True)
    account_id = models.CharField(max_length=60)
    username = models.CharField(max_length=120, blank=True)
    encrypted_token = models.TextField()
    expires_at = models.DateTimeField(null=True, blank=True)
    refreshed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=255, blank=True)
    connected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    def __str__(self):
        return f"{self.get_provider_display()}: {self.username or self.account_id}"

    @property
    def token(self):
        return crypto.decrypt(self.encrypted_token)

    @token.setter
    def token(self, value):
        self.encrypted_token = crypto.encrypt(value)

    @property
    def days_left(self):
        return (self.expires_at - timezone.now()).days if self.expires_at else None
