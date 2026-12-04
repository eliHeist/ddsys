from django.urls import path

from .views import inbox, webhook

app_name = "inbox"

urlpatterns = [
    path("", inbox.inbox, name="inbox"),
    path("<int:pk>/", inbox.inbox, name="conversation"),
    path("<int:pk>/messages/", inbox.messages, name="messages"),
    path("<int:pk>/reply/", inbox.send_reply, name="reply"),
    path("<int:pk>/template/", inbox.send_template, name="template"),
    path("<int:pk>/draft/", inbox.redraft, name="redraft"),
    path("<int:pk>/draft/<int:message_pk>/discard/", inbox.discard, name="discard"),
    path("<int:pk>/link/", inbox.link, name="link"),
    path("<int:pk>/new-client/", inbox.new_client, name="new-client"),
    path("<int:pk>/pause/", inbox.pause, name="pause"),
    path("<int:pk>/close/", inbox.close, name="close"),
    path("webhook/meta/", webhook.meta, name="webhook-meta"),
]
