import mimetypes
import secrets
from pathlib import Path

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core import signing
from django.core.files.storage import default_storage
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import aget_object_or_404
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_POST

from apps.core import integrations, services, sharing
from apps.core.forms import CompanySettingsForm, StaffCreateForm, StaffEditForm
from apps.core.http import (arender, avalidate, error_response, form_errors, form_page, hx_redirect, redirect_with_message,
                            service_errors, staff_required)
from apps.core.models import CompanySettings, ConnectedAccount, StaffProfile

ADMIN = (StaffProfile.Role.ADMIN,)


@staff_required(*ADMIN)
async def company(request):
    return await form_page(
        request, form_class=CompanySettingsForm, instance=await CompanySettings.aload(),
        success_url=reverse("core:company"), title="Company settings",
        extra={"subtitle": "Printed on quotations, invoices and receipts."})


@staff_required(*ADMIN)
async def staff_list(request):
    people = [s async for s in StaffProfile.objects.select_related("user")]
    return await arender(request, "core/staff_list.html", {"people": people})


@staff_required(*ADMIN)
@service_errors
async def staff_create(request):
    form = StaffCreateForm(request.POST or None)
    if request.method == "POST":
        if not await avalidate(form):
            return await error_response(request, form_errors(form))
        profile = await services.create_staff(request.actor, base_url=request.build_absolute_uri("/"), **form.cleaned_data)
        return redirect_with_message(request, reverse("core:staff"),
                                     f"{profile.user.first_name} added. We've emailed {profile.user.email} a link to choose their password.")
    return await arender(request, "core/form.html", {
        "form": form, "title": "Add a staff member", "cancel_url": reverse("core:staff"), "submit": "Add and send invite",
        "subtitle": "They get an email with their details and a link to choose their own password."})


@staff_required(*ADMIN)
@require_POST
@service_errors
async def staff_invite(request, pk):
    profile = await services.resend_invite(await aget_object_or_404(StaffProfile, pk=pk), request.actor,
                                           base_url=request.build_absolute_uri("/"))
    return redirect_with_message(request, reverse("core:staff"), f"New sign-in link sent to {profile.user.email}.")


@staff_required(*ADMIN)
async def staff_edit(request, pk):
    profile = await StaffProfile.objects.select_related("user").aget(pk=pk)
    return await form_page(request, form_class=StaffEditForm, instance=profile, success_url=reverse("core:staff"),
                           title=f"Edit {profile.user.get_full_name() or profile.user.email}",
                           cancel_url=reverse("core:staff"))


@staff_required()
async def media_file(request, path):
    """Uploaded files (expense receipts, the company logo), for signed-in staff only. Django serves them itself, so
    they are never public, even with no web server in front configured for /media/."""
    root = Path(settings.MEDIA_ROOT).resolve()
    target = (root / path).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise Http404
    return FileResponse(target.open("rb"), filename=target.name, as_attachment=request.GET.get("download") == "1")


# --- Integrations: setup guides for outside services (apps/core/integrations.py) ---

@staff_required(*ADMIN)
async def integrations_list(request):
    return await arender(request, "core/integrations.html", {
        "items": integrations.INTEGRATIONS, "labels": integrations.STATUS_LABELS, "jobs": await sync_to_async(integrations.jobs_status)()})


@staff_required(*ADMIN)
async def integration_detail(request, slug):
    item = integrations.get(slug)
    if item is None:
        raise Http404
    webhook_url = request.build_absolute_uri(reverse(item.webhook)) if item.webhook else ""
    if webhook_url.startswith("http://") and not settings.DEBUG:
        webhook_url = "https://" + webhook_url.removeprefix("http://")
    fill = {"{webhook_url}": webhook_url, "{jobs_url}": reverse("core:jobs"), "{site_url}": settings.SITE_URL,
            "{oauth_redirect}": _oauth_redirect(item.slug),
            "{env_file}": str(Path(settings.BASE_DIR) / "dakdot" / ".env")}

    def filled(html):
        for key, value in fill.items():
            html = html.replace(key, value)
        return mark_safe(html)

    return await arender(request, "core/integration_detail.html", {
        "item": item, "label": integrations.STATUS_LABELS[await sync_to_async(lambda: item.status)()],
        "webhook_url": webhook_url,
        "testable": item.test is not None, "account": await sync_to_async(lambda: item.account)(),
        "steps": [(title, filled(body)) for title, body in item.steps], "env_help": filled(integrations.ENV_HELP),
        "env_block": "\n".join(f"{s.name}={s.example if s.example and not s.is_set else ''}" for s in item.settings)})


@staff_required(*ADMIN)
@require_POST
async def integration_test(request, slug):
    item = integrations.get(slug)
    if item is None or item.test is None:
        raise Http404
    try:
        message, ok = await sync_to_async(item.test)(), True  # reads the database too
    except ValidationError as error:
        message, ok = error.messages[0], False
    return await arender(request, "core/partials/integration_test.html", {"message": message, "ok": ok})


@staff_required(*ADMIN)
async def jobs(request):
    return await arender(request, "core/jobs.html", {
        "jobs": await sync_to_async(integrations.jobs_status)(), "base_dir": settings.BASE_DIR,
        "local_cache": "locmem" in settings.CACHES["default"]["BACKEND"].lower()})


# --- Connecting an account with its sign-in (OAuth): Instagram ---

OAUTH_SALT = "dakdot.oauth-state"


def _oauth_redirect(slug):
    return settings.SITE_URL + reverse("core:integration-callback", args=[slug])


@staff_required(*ADMIN)
async def integration_connect(request, slug):
    """Send the admin to sign in to the account; it comes back to integration_callback."""
    from apps.inbox.channels import instagram

    if slug != "instagram":
        raise Http404
    if not instagram.app_configured():
        return redirect_with_message(request, reverse("core:integration", args=[slug]),
                                     "Set INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET first.", "error")
    state = signing.dumps({"user": str(request.actor.pk), "nonce": secrets.token_urlsafe(16)}, salt=OAUTH_SALT)
    await request.session.aset("oauth_state", state)
    return HttpResponseRedirect(instagram.authorize_url(_oauth_redirect(slug), state))


@staff_required(*ADMIN)
async def integration_callback(request, slug):
    from apps.inbox.channels import instagram

    if slug != "instagram":
        raise Http404
    back = reverse("core:integration", args=[slug])
    state = request.GET.get("state", "")
    if not state or state != await request.session.aget("oauth_state"):
        return redirect_with_message(request, back, "That sign-in link is old or not ours. Press Connect again.", "error")
    await request.session.apop("oauth_state", None)
    if request.GET.get("error") or not request.GET.get("code"):
        reason = request.GET.get("error_description") or request.GET.get("error_reason") or "it was cancelled"
        return redirect_with_message(request, back, f"Instagram was not connected: {reason}.", "error")
    code = request.GET["code"].removesuffix("#_")  # Instagram appends #_ to the code (confirm)
    try:
        account = await sync_to_async(instagram.connect)(code, _oauth_redirect(slug), request.actor)
    except ValidationError as error:
        return redirect_with_message(request, back, error.messages[0], "error")
    return redirect_with_message(request, back, f"Connected @{account.username or account.account_id}.")


@staff_required(*ADMIN)
@require_POST
async def integration_disconnect(request, slug):
    await ConnectedAccount.objects.filter(provider=slug).adelete()
    return redirect_with_message(request, reverse("core:integration", args=[slug]),
                                 "Disconnected. Dakdot no longer has access.")


async def shared_file(request, token):
    """A file Dakdot chose to share, through a signed link that expires (apps/core/sharing.py). No sign-in: the
    signature is the permission. Used by Instagram to fetch PDFs and post pictures."""
    payload = sharing.load(token)
    if payload is None:
        raise Http404
    if "doc" in payload:
        from apps.inbox.channels import document_pdf
        from apps.billing.models import Invoice, Quotation, Receipt

        kind, pk = payload["doc"]
        model = {"invoice": Invoice, "quotation": Quotation, "receipt": Receipt}.get(kind)
        document = await model.objects.filter(pk=pk).afirst() if model else None
        if document is None:
            raise Http404
        filename, data = await sync_to_async(document_pdf)(document)
        response = HttpResponse(data, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        return response
    name = payload.get("file", "")
    if not name or not await sync_to_async(default_storage.exists)(name):
        raise Http404
    handle = await sync_to_async(default_storage.open)(name, "rb")
    return FileResponse(handle, content_type=mimetypes.guess_type(name)[0] or "application/octet-stream")


# --- The Design page: every token and component of the Dakdot look, light and dark ---

@staff_required()
async def design(request):
    from types import SimpleNamespace

    from apps.core import charts

    services = [SimpleNamespace(code="dev", name="Development"), SimpleNamespace(code="brand", name="Brand design"),
                SimpleNamespace(code="motion", name="Motion")]
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    sample = {"dev": [4.2, 3.1, 5.0, 6.4, 3.8, 7.2, 5.5, 6.1, 8.0, 6.6, 7.4, 9.1],
              "brand": [1.2, 2.4, 1.8, 2.2, 3.0, 1.6, 2.8, 2.0, 2.5, 3.4, 2.1, 2.9],
              "motion": [0.8, 0.0, 1.4, 0.6, 1.1, 0.9, 0.0, 1.8, 1.2, 0.7, 1.5, 2.2],
              "none": [0.3, 0.5, 0.2, 0.4, 0.0, 0.6, 0.3, 0.2, 0.5, 0.1, 0.4, 0.3]}
    names = {"dev": "Development", "brand": "Brand design", "motion": "Motion", "none": "Not tagged"}
    series = [{"key": k, "name": names[k], "values": [int(v * 1_000_000) for v in sample[k]]} for k in sample]
    statuses = [("draft", "Draft", ""), ("issued", "Issued", ""), ("issued", "Waiting", "quote"), ("partial", "Partly paid", ""),
                ("paid", "Paid", ""), ("overdue", "Overdue", ""), ("void", "Void", ""), ("approved", "Approved", "post"),
                ("failed", "Failed", "post")]
    return await arender(request, "core/design.html", {
        "services": services, "statuses": statuses,
        "chart": charts.stacked(months, series),
        "share": charts.share([{"key": s["key"], "name": s["name"], "value": sum(s["values"])} for s in series]),
        "neutrals": ["50", "100", "200", "300", "400", "500", "600", "700", "800", "900", "950"],
        "surfaces": [("bg", "Page"), ("surface", "Surface"), ("raised", "Raised"), ("rule", "Rule"),
                     ("rule-strong", "Strong rule"), ("muted", "Muted text"), ("fg", "Text")],
        "status_tokens": [("success", "Success"), ("warning", "Warning"), ("danger", "Danger")],
        "accounts": [("stanbic", "Stanbic"), ("momo", "MTN MoMo"), ("cash", "Cash")],
    })
