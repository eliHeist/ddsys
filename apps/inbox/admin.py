from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import Conversation, Message


class MessageInline(admin.TabularInline):
    model = Message
    extra = 0
    can_delete = False
    fields = ("direction", "kind", "body", "status", "sent_at", "sent_by", "ai_intent", "ai_reason")
    readonly_fields = fields


@admin.register(Conversation)
class ConversationAdmin(SimpleHistoryAdmin):
    list_display = ("__str__", "external_id", "client", "status", "last_message_at")
    list_filter = ("status", "channel")
    search_fields = ("external_id", "profile_name", "client__name")
    readonly_fields = ("channel", "external_id", "last_inbound_at", "last_message_at")
    inlines = (MessageInline,)
