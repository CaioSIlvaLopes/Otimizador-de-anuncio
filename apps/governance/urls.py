"""Rotas do Painel Operacional e de Gestão Zero-Admin (/dashboard/)."""
from django.urls import path

from .views import (
    account_create,
    account_reset_breaker,
    account_run_watcher,
    account_update,
    accounts_list,
    catalog_bulk_action,
    catalog_create_listing,
    catalog_import_listings,
    catalog_import_sample_csv,
    catalog_list,
    catalog_optimize_listing,
    dashboard_login,
    dashboard_logout,
    dashboard_queue,
    prompt_clone_version,
    prompt_create_or_edit,
    prompt_toggle_active,
    prompts_list,
    prompts_seed_defaults,
    prompts_upgrade_v2,
    proposal_detail,
    proposal_export_zip,
    proposal_generate_images,
    proposal_generate_videos,
    proposal_ml_keywords,
    proposal_source_photo_delete,
    proposal_source_photos_upload,
    proposal_wedrop_check,
    proposals_bulk_action,
    quotas_dashboard,
    studio_preset_delete,
    studio_preset_save,
)

app_name = "dashboard"

urlpatterns = [
    path("", dashboard_queue, name="queue"),
    path("login/", dashboard_login, name="login"),
    path("logout/", dashboard_logout, name="logout"),
    # Catálogo, Importação em Lote & Laboratório de Produtos (Itens 24 e 31)
    path("catalog/", catalog_list, name="catalog_list"),
    path("catalog/new/", catalog_create_listing, name="catalog_new"),
    path("catalog/import/", catalog_import_listings, name="catalog_import"),
    path(
        "catalog/import/sample-csv/",
        catalog_import_sample_csv,
        name="catalog_import_sample_csv",
    ),
    path(
        "catalog/bulk-action/",
        catalog_bulk_action,
        name="catalog_bulk_action",
    ),
    path(
        "catalog/<int:listing_id>/optimize/",
        catalog_optimize_listing,
        name="catalog_optimize",
    ),
    # Revisão de Propostas, Ações em Lote, Estúdio de Mídia v2, Exportação .ZIP e Autosuggest ML (Itens 11, 19, 24, 30, 31, 32)
    path(
        "proposals/bulk-action/",
        proposals_bulk_action,
        name="proposals_bulk_action",
    ),
    path("proposals/<int:proposal_id>/", proposal_detail, name="proposal_detail"),
    path(
        "proposals/<int:proposal_id>/generate-images/",
        proposal_generate_images,
        name="proposal_generate_images",
    ),
    path(
        "proposals/<int:proposal_id>/generate-videos/",
        proposal_generate_videos,
        name="proposal_generate_videos",
    ),
    path(
        "proposals/<int:proposal_id>/source-photos/upload/",
        proposal_source_photos_upload,
        name="proposal_source_photos_upload",
    ),
    path(
        "proposals/<int:proposal_id>/source-photos/<int:photo_id>/delete/",
        proposal_source_photo_delete,
        name="proposal_source_photo_delete",
    ),
    path(
        "proposals/<int:proposal_id>/export-zip/",
        proposal_export_zip,
        name="proposal_export_zip",
    ),
    path(
        "proposals/<int:proposal_id>/ml-keywords/",
        proposal_ml_keywords,
        name="proposal_ml_keywords",
    ),
    path(
        "proposals/<int:proposal_id>/wedrop-check/",
        proposal_wedrop_check,
        name="proposal_wedrop_check",
    ),
    # Presets de Estúdio (Item 32)
    path(
        "studio-presets/save/",
        studio_preset_save,
        name="studio_preset_save",
    ),
    path(
        "studio-presets/<int:preset_id>/delete/",
        studio_preset_delete,
        name="studio_preset_delete",
    ),
    # Contas & Conexões Zero-Admin (Itens 25 e 32)
    path("accounts/", accounts_list, name="accounts_list"),
    path("accounts/", accounts_list, name="accounts_stub"),
    path("accounts/new/", account_create, name="account_create"),
    path(
        "accounts/<int:account_id>/update/",
        account_update,
        name="account_update",
    ),
    path(
        "accounts/<int:account_id>/reset-breaker/",
        account_reset_breaker,
        name="account_reset_breaker",
    ),
    path(
        "accounts/<int:account_id>/run-watcher/",
        account_run_watcher,
        name="account_run_watcher",
    ),
    # Prompts & Blocklist Zero-Admin (Itens 25 e 28)
    path("prompts/", prompts_list, name="prompts_list"),
    path("prompts/", prompts_list, name="prompts_stub"),
    path(
        "prompts/seed-defaults/",
        prompts_seed_defaults,
        name="prompts_seed_defaults",
    ),
    path(
        "prompts/upgrade-v2/",
        prompts_upgrade_v2,
        name="prompts_upgrade_v2",
    ),
    path("prompts/new/", prompt_create_or_edit, name="prompt_new"),
    path(
        "prompts/<int:prompt_id>/edit/",
        prompt_create_or_edit,
        name="prompt_edit",
    ),
    path(
        "prompts/<int:prompt_id>/clone/",
        prompt_clone_version,
        name="prompt_clone",
    ),
    path(
        "prompts/<int:prompt_id>/toggle/",
        prompt_toggle_active,
        name="prompt_toggle",
    ),
    # Cotas & Saúde do Sistema Zero-Admin (Item 25)
    path("quotas/", quotas_dashboard, name="quotas_dashboard"),
    path("quotas/", quotas_dashboard, name="quotas_stub"),
]
