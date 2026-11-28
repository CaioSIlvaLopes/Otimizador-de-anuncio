"""Rotas do Painel Operacional Zero-Terminal (/dashboard/)."""
from django.urls import path

from .views import (
    catalog_create_listing,
    catalog_list,
    catalog_optimize_listing,
    dashboard_accounts_stub,
    dashboard_login,
    dashboard_logout,
    dashboard_prompts_stub,
    dashboard_queue,
    dashboard_quotas_stub,
    proposal_detail,
    proposal_generate_images,
)

app_name = "dashboard"

urlpatterns = [
    path("", dashboard_queue, name="queue"),
    path("login/", dashboard_login, name="login"),
    path("logout/", dashboard_logout, name="logout"),
    path("catalog/", catalog_list, name="catalog_list"),
    path("catalog/new/", catalog_create_listing, name="catalog_new"),
    path(
        "catalog/<int:listing_id>/optimize/",
        catalog_optimize_listing,
        name="catalog_optimize",
    ),
    path("proposals/<int:proposal_id>/", proposal_detail, name="proposal_detail"),
    path(
        "proposals/<int:proposal_id>/generate-images/",
        proposal_generate_images,
        name="proposal_generate_images",
    ),
    path("accounts/", dashboard_accounts_stub, name="accounts_stub"),
    path("prompts/", dashboard_prompts_stub, name="prompts_stub"),
    path("quotas/", dashboard_quotas_stub, name="quotas_stub"),
]
