from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.catalog.views import (
    BrandViewSet,
    CatalogCsvCommitView,
    CatalogCsvExportView,
    CatalogCsvPreviewView,
    CategoryViewSet,
    ProductVariantViewSet,
    ProductViewSet,
)

router = DefaultRouter()
router.register("categories", CategoryViewSet, basename="category")
router.register("brands", BrandViewSet, basename="brand")
router.register("products", ProductViewSet, basename="product")
router.register("variants", ProductVariantViewSet, basename="variant")

urlpatterns = [
    *router.urls,
    path("catalog/export/", CatalogCsvExportView.as_view(), name="catalog-csv-export"),
    path("catalog/import/preview/", CatalogCsvPreviewView.as_view(), name="catalog-csv-preview"),
    path("catalog/import/commit/", CatalogCsvCommitView.as_view(), name="catalog-csv-commit"),
]
