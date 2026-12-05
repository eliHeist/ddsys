from datetime import datetime, timedelta

from django import forms
from django.utils import timezone

from apps.core.forms import Styled

from .models import Post


class PostForm(Styled, forms.ModelForm):
    scheduled_at = forms.DateTimeField(
        required=False, label="Goes out on", help_text="Kampala time. Posts go out within 5 minutes of it.",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"))

    class Meta:
        model = Post
        fields = ("brief", "caption", "hashtags", "alt_text", "scheduled_at")
        widgets = {"brief": forms.Textarea(attrs={"rows": 3, "placeholder": "e.g. Our new A5 notebooks with your logo on "
                                                                              "the cover, for schools' new term"}),
                   "caption": forms.Textarea(attrs={"rows": 9}),
                   "hashtags": forms.TextInput(attrs={"placeholder": "#Kampala #printing"}),
                   "alt_text": forms.Textarea(attrs={"rows": 2})}

    def clean_scheduled_at(self):
        when = self.cleaned_data["scheduled_at"]
        changed = "scheduled_at" in self.changed_data
        if when and changed and when < timezone.now() - timedelta(minutes=5):
            raise forms.ValidationError("That time has passed. Choose a later one, or use Publish now.")
        return when


def default_time():
    """Tomorrow at 7 pm, Kampala: a good default for a new post."""
    tomorrow = timezone.localdate() + timedelta(days=1)
    return timezone.make_aware(datetime(tomorrow.year, tomorrow.month, tomorrow.day, 19, 0))
