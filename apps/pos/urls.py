from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.pos.views import (
    PosBootstrapView,
    PosDeviceViewSet,
    PosHeldSaleViewSet,
    PosOfflineSyncView,
    PosSaleCreateView,
    PosShiftViewSet,
)

router = DefaultRouter()
router.register("pos/devices", PosDeviceViewSet, basename="pos-device")
router.register("pos/shifts", PosShiftViewSet, basename="pos-shift")
router.register("pos/held-sales", PosHeldSaleViewSet, basename="pos-held-sale")

urlpatterns = [
    *router.urls,
    path("pos/bootstrap/", PosBootstrapView.as_view(), name="pos-bootstrap"),
    path("pos/sales/", PosSaleCreateView.as_view(), name="pos-sale-create"),
    path("pos/sync/", PosOfflineSyncView.as_view(), name="pos-offline-sync"),
]
