from datetime import date, datetime, timedelta

from asgiref.sync import sync_to_async
from django.shortcuts import aget_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.core.http import (arender, avalidate, error_response, form_errors, paginate, redirect_with_message,
                            service_errors, staff_required)
from apps.core.permissions import MONEY

from .. import selectors, services
from ..ai import MAX_CAPTION, get_writer
from ..forms import PostForm, default_time
from ..models import Post, PostImage

__all__ = ["planner", "post_new", "post_detail", "post_save", "post_write", "post_images", "image_remove",
           "image_move", "post_approve", "post_unapprove", "post_publish", "post_retry", "post_delete", "ideas",
           "idea_draft"]


def _month(request):
    try:
        year, month = (int(x) for x in request.GET.get("month", "").split("-"))
        return date(year, month, 1)
    except ValueError:
        return timezone.localdate().replace(day=1)


def _connected():
    from apps.inbox.channels import instagram

    return instagram.configured()


@staff_required()
async def planner(request):
    view, tab = request.GET.get("view", "calendar"), request.GET.get("status", "")
    context = {"view": view, "status": tab, "tabs": selectors.TABS, "connected": await sync_to_async(_connected)(),
               "ai": get_writer() is not None}
    if view == "list":
        context["page_obj"] = await paginate(selectors.posts(tab), request, per_page=30)
    else:
        first = _month(request)
        context.update(month=first, weeks=await sync_to_async(selectors.month_grid)(first.year, first.month),
                       prev=(first.replace(day=1) - timedelta(days=1)).strftime("%Y-%m"),
                       next=(first.replace(day=28) + timedelta(days=4)).strftime("%Y-%m"),
                       today=timezone.localdate(), weekdays=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])
    return await arender(request, "social/planner.html", context)


@staff_required()
@service_errors
async def post_new(request):
    """Starts a draft (optionally on a day picked in the calendar, or from a brief) and opens its editor."""
    when = default_time()
    if day := request.GET.get("day"):
        try:
            picked = date.fromisoformat(day)
            when = timezone.make_aware(datetime(picked.year, picked.month, picked.day, 19, 0))
        except ValueError:
            pass
    post = await services.save_post(request.actor, Post(), {"scheduled_at": when, "brief": request.GET.get("brief", "")})
    return redirect_with_message(request, reverse("social:post", args=[post.pk]), "New draft post.")


@staff_required()
async def post_detail(request, pk):
    post = await aget_object_or_404(Post.objects.select_related("approved_by", "created_by"), pk=pk)
    images = [i async for i in post.images.order_by("order")]
    return await arender(request, "social/post_detail.html", {
        "post": post, "images": images, "form": PostForm(instance=post), "editable": post.status in Post.EDITABLE,
        "ai": get_writer() is not None, "max_caption": MAX_CAPTION, "connected": await sync_to_async(_connected)(),
        "notes": [n for n in post.ai_notes.splitlines() if n.strip()]})


def _back(request, pk, message):
    return redirect_with_message(request, reverse("social:post", args=[pk]), message)


@staff_required()
@require_POST
@service_errors
async def post_save(request, pk):
    post = await aget_object_or_404(Post, pk=pk)
    was_approved = post.status == Post.Status.APPROVED
    form = PostForm(request.POST, instance=post)
    if not await avalidate(form):
        return await error_response(request, form_errors(form))
    await services.save_post(request.actor, post, form.cleaned_data)
    return _back(request, pk, "Saved. It needs approving again." if was_approved else "Saved.")


@staff_required()
@require_POST
@service_errors
async def post_write(request, pk):
    post = await aget_object_or_404(Post, pk=pk)
    if brief := request.POST.get("brief", "").strip():
        post = await services.save_post(request.actor, post, {"brief": brief})
    writer, brief, ctx = await sync_to_async(services.caption_request)(request.actor, post)
    # Claude takes a while: only that call runs off the shared database thread, so other requests carry on
    draft = await sync_to_async(writer.caption, thread_sensitive=False)(brief, ctx)
    await sync_to_async(services.apply_caption)(request.actor, post, draft)
    return _back(request, pk, "Claude wrote the caption. Read it through and check its notes before approving.")


@staff_required()
@require_POST
@service_errors
async def post_images(request, pk):
    post = await aget_object_or_404(Post, pk=pk)
    uploads = request.FILES.getlist("images")
    if not uploads:
        return await error_response(request, ["Choose one or more pictures."])
    await services.add_images(request.actor, post, uploads, fit=bool(request.POST.get("fit")))
    return _back(request, pk, f"{len(uploads)} picture{'s' * (len(uploads) != 1)} added.")


@staff_required()
@require_POST
@service_errors
async def image_remove(request, pk):
    image = await aget_object_or_404(PostImage, pk=pk)
    await services.remove_image(request.actor, image)
    return _back(request, image.post_id, "Picture removed.")


@staff_required()
@require_POST
@service_errors
async def image_move(request, pk):
    image = await aget_object_or_404(PostImage, pk=pk)
    await services.move_image(request.actor, image, -1 if request.POST.get("step") == "up" else 1)
    return _back(request, image.post_id, "Order changed.")


@staff_required(*MONEY)
@require_POST
@service_errors
async def post_approve(request, pk):
    post = await services.approve(request.actor, await aget_object_or_404(Post, pk=pk))
    when = timezone.localtime(post.scheduled_at)
    late = " Its time has passed: it goes out within 5 minutes." if when <= timezone.now() else ""
    return _back(request, pk, f"Approved. It goes out on {when:%a %d %b at %H:%M}.{late}")


@staff_required(*MONEY)
@require_POST
@service_errors
async def post_unapprove(request, pk):
    await services.unapprove(request.actor, await aget_object_or_404(Post, pk=pk))
    return _back(request, pk, "Back to a draft. It won't go out until approved again.")


@staff_required(*MONEY)
@require_POST
@service_errors
async def post_publish(request, pk):
    post = await aget_object_or_404(Post, pk=pk)
    post = await sync_to_async(services.publish_now)(request.actor, post)
    if post.status == Post.Status.FAILED:
        return await error_response(request, [f"Not published: {post.error}"])
    return _back(request, pk, "Published on Instagram.")


@staff_required(*MONEY)
@require_POST
@service_errors
async def post_retry(request, pk):
    await services.retry(request.actor, await aget_object_or_404(Post, pk=pk))
    return _back(request, pk, "Approved again: it goes out at its time, or within 5 minutes if that has passed.")


@staff_required()
@require_POST
@service_errors
async def post_delete(request, pk):
    await services.delete_post(request.actor, await aget_object_or_404(Post, pk=pk))
    return redirect_with_message(request, reverse("social:planner"), "Post deleted.")


@staff_required()
@require_POST
@service_errors
async def ideas(request):
    writer, ctx = await sync_to_async(services.ideas_request)(request.actor)
    found = await sync_to_async(writer.ideas, thread_sensitive=False)(10, ctx)
    return await arender(request, "social/partials/_ideas.html", {"ideas": found.ideas})


@staff_required()
@require_POST
@service_errors
async def idea_draft(request):
    brief = request.POST.get("brief", "").strip()
    if not brief:
        return await error_response(request, ["That idea has no brief."])
    post = await services.save_post(request.actor, Post(), {"brief": brief, "scheduled_at": default_time()})
    return redirect_with_message(request, reverse("social:post", args=[post.pk]),
                                 "Draft made from the idea. Press Write with Claude for its caption.")
