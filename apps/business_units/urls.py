from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.business_units.views import (
    BusinessUnitViewSet,
    PublicBusinessUnitListView,
    PublicStorefrontConfigView,
    SystemSettingView,
    UnitOfMeasureViewSet,
)

router = DefaultRouter()
router.register("business-units", BusinessUnitViewSet, basename="business-unit")
router.register("uoms", UnitOfMeasureViewSet, basename="uom")

urlpatterns = [
    *router.urls,
    path("settings/", SystemSettingView.as_view(), name="system-settings"),
    path("storefront/units/", PublicBusinessUnitListView.as_view(), name="storefront-units"),
    path("storefront/config/", PublicStorefrontConfigView.as_view(), name="storefront-config"),
]
