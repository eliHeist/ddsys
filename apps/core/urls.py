from django.urls import path

from apps.api import views as api_views

from . import views

app_name = "core"

urlpatterns = [
    path("company/", views.company, name="company"),
    path("staff/", views.staff_list, name="staff"),
    path("staff/new/", views.staff_create, name="staff-new"),
    path("staff/<int:pk>/", views.staff_edit, name="staff-edit"),
    path("staff/<int:pk>/invite/", views.staff_invite, name="staff-invite"),
    path("integrations/", views.integrations_list, name="integrations"),
    path("integrations/jobs/", views.jobs, name="jobs"),
    path("integrations/<slug:slug>/", views.integration_detail, name="integration"),
    path("integrations/<slug:slug>/test/", views.integration_test, name="integration-test"),
    path("integrations/<slug:slug>/connect/", views.integration_connect, name="integration-connect"),
    path("integrations/<slug:slug>/callback/", views.integration_callback, name="integration-callback"),
    path("integrations/<slug:slug>/disconnect/", views.integration_disconnect, name="integration-disconnect"),
    path("shared/<str:token>/", views.shared_file, name="shared-file"),
    path("design/", views.design, name="design"),
    path("api-keys/", api_views.key_list, name="api-keys"),
    path("api-keys/new/", api_views.key_create, name="api-key-new"),
    path("api-keys/<int:pk>/revoke/", api_views.key_revoke, name="api-key-revoke"),
]
