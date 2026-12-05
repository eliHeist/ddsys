from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import Post, PostImage


class PostImageInline(admin.TabularInline):
    model = PostImage
    extra = 0


@admin.register(Post)
class PostAdmin(SimpleHistoryAdmin):
    list_display = ("title", "status", "scheduled_at", "published_at")
    list_filter = ("status",)
    inlines = [PostImageInline]
