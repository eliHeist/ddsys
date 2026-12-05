from datetime import date, timedelta

from django.db.models import Prefetch
from django.utils import timezone

from .models import Post, PostImage

TABS = [("", "Coming up"), ("draft", "Drafts"), ("approved", "Approved"), ("failed", "Failed"),
        ("published", "Published")]


def posts(tab=""):
    qs = Post.objects.select_related("approved_by", "created_by").prefetch_related(
        Prefetch("images", queryset=PostImage.objects.order_by("order")))
    if tab == "published":
        return qs.filter(status=Post.Status.PUBLISHED).order_by("-published_at")
    if tab:
        return qs.filter(status=tab)
    return qs.exclude(status=Post.Status.PUBLISHED)


def month_grid(year, month):
    """Weeks (Monday first) of the month as lists of (day, [posts]); days outside the month are None."""
    first = date(year, month, 1)
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    start = first - timedelta(days=first.weekday())
    end = last + timedelta(days=6 - last.weekday())
    by_day = {}
    in_range = Post.objects.prefetch_related("images").filter(
        scheduled_at__date__gte=start, scheduled_at__date__lte=end).order_by("scheduled_at")
    for post in in_range:
        by_day.setdefault(timezone.localtime(post.scheduled_at).date(), []).append(post)
    weeks, day = [], start
    while day <= end:
        weeks.append([(day, by_day.get(day, []), day.month == month) for day in
                      (day + timedelta(days=n) for n in range(7))])
        day += timedelta(days=7)
    return weeks
