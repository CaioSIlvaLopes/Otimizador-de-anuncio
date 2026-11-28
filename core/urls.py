"""Mapeamento principal de URLs do projeto."""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from .views import health_check

urlpatterns = [
    path("", RedirectView.as_view(url="/dashboard/", permanent=False), name="root_redirect"),
    path("admin/", admin.site.urls),
    path("health/", health_check, name="health_check"),
    path("vault/", include("apps.accounts_vault.urls")),
    path("dashboard/", include("apps.governance.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
