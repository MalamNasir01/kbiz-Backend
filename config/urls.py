from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path

from apps.core.views import HealthCheckView

# NOTE: Django's built-in admin is intentionally disabled in all environments.
urlpatterns = [
    path("healthz", HealthCheckView.as_view(), name="healthz"),
    path("api/v1/auth/", include("apps.accounts.urls")),
    path("api/v1/", include("apps.accounts.staff_urls")),
    path("api/v1/", include("apps.business_units.urls")),
    path("api/v1/", include("apps.catalog.urls")),
    path("api/v1/", include("apps.inventory.urls")),
    path("api/v1/", include("apps.purchasing.urls")),
    path("api/v1/", include("apps.sales.urls")),
    path("api/v1/", include("apps.pos.urls")),
    path("api/v1/", include("apps.poultry.urls")),
    path("api/v1/", include("apps.crops.urls")),
    path("api/v1/", include("apps.finance.urls")),
    path("api/v1/", include("apps.reports.urls")),
    path("api/v1/", include("apps.audit.urls")),
    # Local development only (empty unless DEBUG); production serves photos from Cloud Storage
    *static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT),
]
