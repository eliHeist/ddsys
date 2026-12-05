"""What needs a person, for the bell in the header (sync: the nav context processor runs while the template
renders). Cached for a minute per role, so it costs a few small queries a minute, not per page."""
from datetime import timedelta

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

CACHE_SECONDS = 60


def alerts(role, *, money, admin):
    key = f"header-alerts:{role}:{money}:{admin}"
    found = cache.get(key)
    if found is None:
        found = _collect(money=money, admin=admin)
        cache.set(key, found, CACHE_SECONDS)
    return found


def _collect(*, money, admin):
    from apps.billing.models import Invoice
    from apps.inbox.selectors import attention_count
    from apps.social.models import Post

    today = timezone.localdate()
    rows = []

    def add(count, one, many, url):
        if count:
            rows.append({"count": count, "text": one if count == 1 else many.format(n=count), "url": url})

    add(attention_count(), "1 chat waiting for a reply", "{n} chats waiting for a reply", reverse("inbox:inbox"))
    add(Invoice.objects.filter(status__in=Invoice.OPEN, due_date__lt=today).count(), "1 invoice overdue",
        "{n} invoices overdue", reverse("billing:invoices") + "?status=overdue")
    add(Post.objects.filter(status=Post.Status.FAILED).count(), "1 post failed to publish",
        "{n} posts failed to publish", reverse("social:planner") + "?view=list&status=failed")
    if money:
        add(Post.objects.filter(status=Post.Status.DRAFT, scheduled_at__lte=timezone.now() + timedelta(days=2))
            .exclude(caption="").count(), "1 post to approve (due within 2 days)",
            "{n} posts to approve (due within 2 days)", reverse("social:planner") + "?view=list&status=draft")
    if admin:
        from apps.core.integrations import jobs_status
        from apps.core.models import ConnectedAccount

        acct = ConnectedAccount.objects.filter(provider="instagram").first()
        if acct and (acct.last_error or (acct.days_left is not None and acct.days_left < 7)):
            rows.append({"count": 1, "text": "Instagram sign-in needs attention",
                         "url": reverse("core:integration", args=["instagram"])})
        late = [j["name"] for j in jobs_status() if not j["ok"]]
        if late:
            rows.append({"count": len(late), "text": "Scheduled job not running: " + ", ".join(late),
                         "url": reverse("core:jobs")})
    return rows
