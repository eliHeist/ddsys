from django.urls import path

from .views import estimates, price_list

app_name = "pricing"

urlpatterns = [
    path("estimates/", estimates.estimate_list, name="estimates"),
    path("estimates/new/", estimates.estimate_create, name="estimate-new"),
    path("estimates/<int:pk>/", estimates.estimate_detail, name="estimate"),
    path("estimates/<int:pk>/edit/", estimates.estimate_edit, name="estimate-edit"),
    path("estimates/<int:pk>/delete/", estimates.estimate_delete, name="estimate-delete"),
    path("estimates/<int:pk>/fill/", estimates.estimate_fill, name="estimate-fill"),
    path("estimates/<int:pk>/set-price/", estimates.estimate_set_price, name="estimate-set-price"),
    path("estimates/<int:pk>/approve/", estimates.estimate_approve, name="estimate-approve"),
    path("estimates/<int:pk>/reopen/", estimates.estimate_reopen, name="estimate-reopen"),
    path("estimates/<int:pk>/reject/", estimates.estimate_reject, name="estimate-reject"),
    path("estimates/<int:pk>/quote/", estimates.estimate_quote, name="estimate-quote"),
    path("estimates/<int:pk>/ai/", estimates.estimate_ai, name="estimate-ai"),
    path("price-list/", price_list.cost_item_list, name="price-list"),
    path("price-list/new/", price_list.cost_item_new, name="price-list-new"),
    path("price-list/<int:pk>/edit/", price_list.cost_item_edit, name="price-list-edit"),
]
