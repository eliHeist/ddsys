from django.conf import settings
from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.models import TimeStampedModel


class Post(TimeStampedModel):
    """A social media post: drafted (often with Claude), approved by finance or an admin, then published by the
    system at `scheduled_at` (manage.py publish_posts). Instagram for now; X later."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        APPROVED = "approved", "Approved"
        PUBLISHING = "publishing", "Publishing"
        PUBLISHED = "published", "Published"
        FAILED = "failed", "Failed"

    class Channel(models.TextChoices):
        INSTAGRAM = "instagram", "Instagram"

    EDITABLE = (Status.DRAFT, Status.APPROVED, Status.FAILED)

    brief = models.TextField(blank=True, help_text="What the post is about: the product, offer or news, in a few words")
    caption = models.TextField(blank=True)
    hashtags = models.CharField(max_length=600, blank=True, help_text="Separated by spaces, e.g. #Kampala #printing")
    alt_text = models.CharField(max_length=1000, blank=True, help_text="Describes the picture for people who can't see it")
    channel = models.CharField(max_length=15, choices=Channel.choices, default=Channel.INSTAGRAM)
    scheduled_at = models.DateTimeField(null=True, blank=True, help_text="When it goes out (Kampala time)")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    error = models.CharField(max_length=255, blank=True)
    source = models.CharField(max_length=10, choices=[("manual", "Manual"), ("ai", "Claude")], default="manual")
    ai_notes = models.TextField(blank=True, help_text="Claude's suggestions: best time, things to check")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    external_id = models.CharField(max_length=60, blank=True, help_text="Instagram's media id once published")
    permalink = models.URLField(blank=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ("scheduled_at", "pk")

    def __str__(self):
        return self.title

    @property
    def title(self):
        text = (self.brief or self.caption or "Untitled post").strip().splitlines()[0]
        return text[:60] + ("…" if len(text) > 60 else "")

    @property
    def tags(self):
        return [t for t in self.hashtags.split() if t.startswith("#")]

    @property
    def full_caption(self):
        """What Instagram gets: the caption, then the hashtags on their own line."""
        return "\n\n".join(part for part in (self.caption.strip(), " ".join(self.tags)) if part)


class PostImage(models.Model):
    """A picture of a post, in order (one = a photo post, 2 to 10 = a carousel). `prepared` is the JPEG Instagram
    gets, fitted to its sizes; `image` is what was uploaded."""

    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField(upload_to="social/%Y/%m/")
    prepared = models.ImageField(upload_to="social/%Y/%m/")
    order = models.PositiveSmallIntegerField(default=1)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("order", "pk")
