"""Writes for the post planner. Anyone drafts; finance and admins approve (a post speaks for the company); the
system publishes approved posts when their time comes (manage.py publish_posts)."""
import logging
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core.async_utils import service
from apps.core.permissions import EVERYONE, MONEY, require_role

from . import ai, images
from .models import Post, PostImage

log = logging.getLogger(__name__)

MAX_IMAGES = 10  # a carousel (confirm)
INTERRUPTED = timedelta(minutes=15)  # a post "publishing" for longer than this was interrupted


def _editable(post):
    if post.status not in Post.EDITABLE:
        raise ValidationError("This post is being published or is already out: it can't be changed.")


def _back_to_draft(post):
    """Any change to an approved post needs approving again."""
    if post.status in (Post.Status.APPROVED, Post.Status.FAILED):
        post.status, post.approved_by, post.approved_at, post.error = Post.Status.DRAFT, None, None, ""


@service
@transaction.atomic
def save_post(by, post, data):
    """Create (post without pk) or change a post from the editor's fields."""
    require_role(by, *EVERYONE)
    if post.pk:
        post = Post.objects.select_for_update().get(pk=post.pk)
        _editable(post)
        _back_to_draft(post)
    else:
        post.created_by = by
    for field in ("brief", "caption", "hashtags", "alt_text", "scheduled_at", "channel"):
        if field in data:
            setattr(post, field, data[field])
    post.hashtags = " ".join(("#" + t.lstrip("#")) for t in post.hashtags.replace(",", " ").split() if t.strip("#"))
    if len(post.full_caption) > ai.MAX_CAPTION:
        raise ValidationError(f"The caption and hashtags come to {len(post.full_caption):,} characters; Instagram "
                              f"allows {ai.MAX_CAPTION:,}.")
    if len(post.tags) > ai.MAX_HASHTAGS:
        raise ValidationError(f"{len(post.tags)} hashtags: Instagram allows {ai.MAX_HASHTAGS}.")
    post.save()
    return post


@service
@transaction.atomic
def add_images(by, post, uploads, *, fit=False):
    require_role(by, *EVERYONE)
    post = Post.objects.select_for_update().get(pk=post.pk)
    _editable(post)
    count = post.images.count()
    if count + len(uploads) > MAX_IMAGES:
        raise ValidationError(f"A post has at most {MAX_IMAGES} pictures.")
    prepared = [images.prepare(upload, fit=fit) for upload in uploads]  # all checked before any is saved
    for n, (upload, (jpeg, width, height)) in enumerate(zip(uploads, prepared), start=count + 1):
        upload.seek(0)
        image = PostImage(post=post, order=n, width=width, height=height)
        image.image.save(upload.name, upload, save=False)
        image.prepared.save(jpeg.name, jpeg, save=False)
        image.save()
    _back_to_draft(post)
    post.save()
    return post


@service
@transaction.atomic
def remove_image(by, image):
    require_role(by, *EVERYONE)
    post = Post.objects.select_for_update().get(pk=image.post_id)
    _editable(post)
    image.image.delete(save=False)
    image.prepared.delete(save=False)
    image.delete()
    for n, other in enumerate(post.images.all(), start=1):
        if other.order != n:
            other.order = n
            other.save(update_fields=["order"])
    _back_to_draft(post)
    post.save()
    return post


@service
@transaction.atomic
def move_image(by, image, step):
    """Move a picture one place earlier (-1) or later (+1) in the carousel."""
    require_role(by, *EVERYONE)
    post = Post.objects.select_for_update().get(pk=image.post_id)
    _editable(post)
    ordered = list(post.images.all())
    i = next(n for n, other in enumerate(ordered) if other.pk == image.pk)
    j = i + step
    if 0 <= j < len(ordered):
        ordered[i], ordered[j] = ordered[j], ordered[i]
        for n, other in enumerate(ordered, start=1):
            PostImage.objects.filter(pk=other.pk).update(order=n)
        _back_to_draft(post)
        post.save()
    return post


def _writer():
    writer = ai.get_writer()
    if writer is None:
        raise ValidationError("Claude is not set up (ANTHROPIC_API_KEY). Write the caption yourself.")
    return writer


def _recent(exclude=None, count=5):
    return list(Post.objects.exclude(pk=exclude).exclude(caption="").order_by("-scheduled_at")
                .values_list("caption", flat=True)[:count])


def caption_request(by, post):
    """Step 1 of "Write with Claude" (database): what Claude is sent. Returns (writer, brief, context)."""
    require_role(by, *EVERYONE)
    _editable(post)
    if not post.brief.strip():
        raise ValidationError("Write a short brief first: what the post is about.")
    return _writer(), post.brief, ai.context(_recent(post.pk))


def apply_caption(by, post, draft):
    """Step 3 (database): save Claude's caption, flagging any amount not on the price list or in the brief."""
    from apps.inbox.context import amounts_in

    notes = list(draft.notes)
    unknown = sorted(amounts_in(draft.caption) - ai.allowed_amounts(post.brief))
    if unknown:
        notes.insert(0, "Check these amounts: they are not on the price list or in the brief: "
                     + ", ".join(f"{a:,.0f}" for a in unknown) + ".")
    if draft.best_time:
        notes.insert(0, f"Best time: {draft.best_time}")
    data = {"caption": draft.caption.strip(), "hashtags": " ".join(draft.hashtags[:ai.MAX_HASHTAGS]),
            "alt_text": draft.alt_text[:1000]}
    post = save_post.sync(by, post, data)
    post.source, post.ai_notes = "ai", "\n".join(notes)
    post.save(update_fields=["source", "ai_notes", "updated_at"])
    return post


def write_caption(by, post):
    """Claude drafts the caption, hashtags and alt text from the brief (all three steps, for tests and scripts;
    the view runs step 2, the slow AI call, off the shared database thread)."""
    writer, brief, ctx = caption_request(by, post)
    return apply_caption(by, post, writer.caption(brief, ctx))


def ideas_request(by):
    """What Claude is sent for "Ideas for the month". Returns (writer, context). Nothing is saved."""
    require_role(by, *EVERYONE)
    return _writer(), ai.context(_recent(count=10))


@service
@transaction.atomic
def approve(by, post):
    require_role(by, *MONEY)
    post = Post.objects.select_for_update().get(pk=post.pk)
    if post.status != Post.Status.DRAFT:
        raise ValidationError("Only a draft can be approved.")
    problems = []
    if not post.images.exists():
        problems.append("add at least one picture (Instagram posts need one)")
    if not post.caption.strip():
        problems.append("write the caption")
    if not post.scheduled_at:
        problems.append("choose when it goes out")
    if problems:
        raise ValidationError("Before approving: " + "; ".join(problems) + ".")
    post.status, post.approved_by, post.approved_at, post.error = Post.Status.APPROVED, by, timezone.now(), ""
    post.save()
    return post


@service
@transaction.atomic
def unapprove(by, post):
    require_role(by, *MONEY)
    post = Post.objects.select_for_update().get(pk=post.pk)
    _editable(post)
    _back_to_draft(post)
    post.save()
    return post


@service
@transaction.atomic
def delete_post(by, post):
    """Drafts and failed posts can be deleted (nothing went out). Published posts stay as a record."""
    require_role(by, *EVERYONE)
    post = Post.objects.select_for_update().get(pk=post.pk)
    if post.status not in (Post.Status.DRAFT, Post.Status.FAILED):
        raise ValidationError("Only a draft can be deleted. Send an approved post back to draft first.")
    if post.status == Post.Status.FAILED:
        require_role(by, *MONEY)
    for image in post.images.all():
        image.image.delete(save=False)
        image.prepared.delete(save=False)
    post.delete()


# --- Publishing ---

def _claim(post_id, *, now_ok=False):
    """Mark the post as being published, so two runs (or a person and the job) never publish it twice."""
    with transaction.atomic():
        post = Post.objects.select_for_update().filter(pk=post_id).first()
        if post is None:
            return None
        if post.status != Post.Status.APPROVED:
            return None
        if not now_ok and (not post.scheduled_at or post.scheduled_at > timezone.now()):
            return None
        post.status = Post.Status.PUBLISHING
        post.save(update_fields=["status", "updated_at"])
        return post


def _publish(post):
    from apps.core import sharing

    from . import instagram

    urls = [sharing.file_url(image.prepared.name) for image in post.images.all()]
    try:
        media_id, permalink = instagram.publish(urls, post.full_caption, post.alt_text)
    except ValidationError as error:
        post.status, post.error = Post.Status.FAILED, error.messages[0][:255]
        post.save(update_fields=["status", "error", "updated_at"])
        return post
    except Exception as error:  # noqa: BLE001 (a bug must not leave the post stuck in "publishing")
        log.exception("social: publishing post %s", post.pk)
        post.status, post.error = Post.Status.FAILED, f"Unexpected error: {error}"[:255]
        post.save(update_fields=["status", "error", "updated_at"])
        return post
    post.status, post.error, post.published_at = Post.Status.PUBLISHED, "", timezone.now()
    post.external_id, post.permalink = media_id, permalink
    post.save(update_fields=["status", "error", "published_at", "external_id", "permalink", "updated_at"])
    return post


def publish_now(by, post):
    """Publish an approved (or failed, after "Try again") post at once. Not one transaction: Instagram is slow."""
    require_role(by, *MONEY)
    if post.status == Post.Status.FAILED:
        post = retry.sync(by, post)
    if post.status != Post.Status.APPROVED:
        raise ValidationError("Approve the post first.")
    claimed = _claim(post.pk, now_ok=True)
    if claimed is None:
        raise ValidationError("This post is already being published.")
    return _publish(claimed)


@service
@transaction.atomic
def retry(by, post):
    """A failed post goes back to approved, to be published at its time (or now, if that has passed)."""
    require_role(by, *MONEY)
    post = Post.objects.select_for_update().get(pk=post.pk)
    if post.status != Post.Status.FAILED:
        raise ValidationError("Only a failed post can be tried again.")
    post.status, post.error = Post.Status.APPROVED, ""
    post.save()
    return post


def publish_due(limit=10):
    """The job: publish approved posts whose time has come. Returns the posts tried. A post left "publishing" by an
    interrupted run is marked failed, not tried again: it may already be on Instagram, so a person checks first."""
    Post.objects.filter(status=Post.Status.PUBLISHING, updated_at__lt=timezone.now() - INTERRUPTED).update(
        status=Post.Status.FAILED, updated_at=timezone.now(),
        error="Publishing was interrupted. Check Instagram: if the post isn't there, press Try again.")
    due = list(Post.objects.filter(status=Post.Status.APPROVED, scheduled_at__lte=timezone.now())
               .order_by("scheduled_at").values_list("pk", flat=True)[:limit])
    done = []
    for pk in due:
        post = _claim(pk)
        if post is not None:
            done.append(_publish(post))
    return done
