from django import forms

from apps.core.forms import Styled

from .models import Client


class ClientForm(Styled, forms.ModelForm):
    class Meta:
        model = Client
        fields = ("name", "contact_person", "phone", "email", "instagram", "address", "tin", "notes", "is_active")

    def clean_instagram(self):
        return self.cleaned_data["instagram"].strip().lstrip("@").lower()
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}
