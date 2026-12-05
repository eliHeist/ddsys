from functools import partial

from django import forms
from django.contrib.auth import get_user_model

from apps.core.forms import KIT_WIDGET_CLASSES, ChipSelect, Styled

from .models import Project, ProjectSecret, Service


def services_field():
    """Several services, as chips with their colour dot. Values are codes, so the chips can pick the colour."""
    return forms.ModelMultipleChoiceField(queryset=Service.objects.all(), to_field_name="code", required=False,
                                          widget=ChipSelect(dot="service"), label="Services")


class ProjectForm(Styled, forms.ModelForm):
    """Client work or an internal project. The kind is fixed by the page that creates it (?kind=internal) and
    never changes on edit; internal projects have no client field. Products use ProductForm."""

    services = services_field()

    class Meta:
        model = Project
        fields = ("title", "client", "status", "lead", "start_date", "due_date", "services", "description")
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, kind=Project.Kind.CLIENT, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.kind = self.instance.kind if self.instance.pk else kind
        if self.instance.kind == Project.Kind.INTERNAL:
            del self.fields["client"]
        else:
            self.fields["client"].required = True
            self.fields["client"].queryset = self.fields["client"].queryset.filter(is_active=True)
            self.fields["client"].help_text = ""
        self.fields["lead"].queryset = get_user_model().objects.filter(staff__is_active=True)


class ProductForm(Styled, forms.ModelForm):
    """One of Dakdot's own products: a name, its code and whether it is still sold. No client, lead or dates."""

    STATUSES = [(Project.Status.ACTIVE, "Active"), (Project.Status.ON_HOLD, "On hold"),
                (Project.Status.COMPLETED, "Retired")]

    status = forms.ChoiceField(choices=STATUSES, initial=Project.Status.ACTIVE)
    services = services_field()

    class Meta:
        model = Project
        fields = ("title", "code", "status", "services", "description")
        labels = {"title": "Name"}
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.kind = Project.Kind.PRODUCT
        self.fields["code"].required = True
        self.fields["code"].help_text = ("A short fixed key, e.g. dotscholar. The product's app sees it through "
                                         "the API, so avoid changing it once the app uses it.")


def form_for(kind):
    """The form class for a project of this kind."""
    if kind == Project.Kind.PRODUCT:
        return ProductForm
    return partial(ProjectForm, kind=kind)


class SecretForm(Styled, forms.ModelForm):
    """Add or change a project secret. The labels follow the kind: a variable has a name and a value, a login has
    a username, a password and a sign-in link. When editing, an empty value keeps the saved one."""

    value = forms.CharField(strip=False)

    class Meta:
        model = ProjectSecret
        fields = ("title", "name", "value", "link")

    def __init__(self, *args, project, kind, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.project, self.kind, self.user = project, kind, user
        editing = self.instance.pk is not None
        f = self.fields

        if kind == ProjectSecret.Kind.LOGIN:
            f["title"].help_text = "What the account is for, e.g. Django admin, cPanel, Google Workspace"
            f["name"].label, f["name"].help_text = "Username or email", ""
            f["value"].label = "Password"
            f["value"].widget = forms.PasswordInput(attrs={"autocomplete": "new-password", "class": KIT_WIDGET_CLASSES["input"]})
            f["link"].label, f["link"].help_text = "Sign-in link", "Where you sign in, e.g. https://example.com/admin/"
        else:
            f["title"].help_text = "What it is, e.g. Stripe live secret key"
            f["name"].label, f["name"].help_text = "Variable name", "As it goes in a .env file, e.g. STRIPE_SECRET_KEY"
            f["name"].widget.attrs.update({"class": f'{KIT_WIDGET_CLASSES["input"]} font-mono', "spellcheck": "false"})
            f["value"].widget = forms.Textarea(attrs={"rows": 3, "spellcheck": "false", "autocomplete": "off",
                                                      "class": f'{KIT_WIDGET_CLASSES["textarea"]} font-mono'})
            del f["link"]

        if editing:
            f["value"].required = False
            f["value"].help_text = "Leave empty to keep the saved one."

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if self.kind == ProjectSecret.Kind.VARIABLE:
            taken = ProjectSecret.objects.filter(project=self.project, kind=self.kind, name=name).exclude(pk=self.instance.pk)
            if taken.exists():
                raise forms.ValidationError("This project already has a variable with this name.")
        return name

    def save(self, commit=True):
        secret = super().save(commit=False)
        if secret.pk is None:
            secret.project, secret.kind, secret.created_by = self.project, self.kind, self.user
        secret.updated_by = self.user
        if self.cleaned_data["value"]:
            secret.value = self.cleaned_data["value"]
        if commit:
            secret.save()
        return secret
