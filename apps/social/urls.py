from django.urls import path

from . import views

app_name = "social"

urlpatterns = [
    path("", views.planner, name="planner"),
    path("new/", views.post_new, name="post-new"),
    path("ideas/", views.ideas, name="ideas"),
    path("ideas/draft/", views.idea_draft, name="idea-draft"),
    path("<int:pk>/", views.post_detail, name="post"),
    path("<int:pk>/save/", views.post_save, name="post-save"),
    path("<int:pk>/write/", views.post_write, name="post-write"),
    path("<int:pk>/images/", views.post_images, name="post-images"),
    path("<int:pk>/approve/", views.post_approve, name="post-approve"),
    path("<int:pk>/unapprove/", views.post_unapprove, name="post-unapprove"),
    path("<int:pk>/publish/", views.post_publish, name="post-publish"),
    path("<int:pk>/retry/", views.post_retry, name="post-retry"),
    path("<int:pk>/delete/", views.post_delete, name="post-delete"),
    path("images/<int:pk>/remove/", views.image_remove, name="image-remove"),
    path("images/<int:pk>/move/", views.image_move, name="image-move"),
]
