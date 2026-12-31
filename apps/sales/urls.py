from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.sales.views import (
    AdminOrderViewSet,
    CustomerOwnOrdersView,
    CustomerOwnProfileView,
    DeliveryZoneViewSet,
    PublicDeliveryZoneListView,
    StorefrontCheckoutView,
    StorefrontOrderTrackView,
    StorefrontProductDetailView,
    StorefrontProductListView,
)

router = DefaultRouter()
router.register("delivery-zones", DeliveryZoneViewSet, basename="delivery-zone")
router.register("orders", AdminOrderViewSet, basename="order")

urlpatterns = [
    *router.urls,
    path("storefront/products/", StorefrontProductListView.as_view(), name="storefront-products"),
    path(
        "storefront/products/<slug:slug>/",
        StorefrontProductDetailView.as_view(),
        name="storefront-product-detail",
    ),
    path(
        "storefront/delivery-zones/",
        PublicDeliveryZoneListView.as_view(),
        name="storefront-delivery-zones",
    ),
    path("storefront/orders/", StorefrontCheckoutView.as_view(), name="storefront-checkout"),
    path("storefront/orders/track/", StorefrontOrderTrackView.as_view(), name="storefront-track"),
    path("storefront/my-orders/", CustomerOwnOrdersView.as_view(), name="storefront-my-orders"),
    path("storefront/my-profile/", CustomerOwnProfileView.as_view(), name="storefront-my-profile"),
]
