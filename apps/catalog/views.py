from __future__ import annotations

from typing import cast
from uuid import UUID

from django.db.models import Q
from django.http import HttpResponse
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User, UserRole
from apps.accounts.permissions import (
    IsOwnerOrManager,
    IsStaffUser,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.audit.services import record_audit_event
from apps.business_units.models import UnitOfMeasure
from apps.catalog.csv_io import commit_catalog_csv, export_catalog_csv, preview_catalog_csv
from apps.catalog.models import Brand, Category, Product, ProductVariant
from apps.catalog.photos import delete_stored_photo, store_product_photo
from apps.catalog.serializers import (
    BrandSerializer,
    CategorySerializer,
    CsvImportCommitResponseSerializer,
    CsvImportPreviewResponseSerializer,
    CsvImportRequestSerializer,
    NewProductSerializer,
    NewSizeSerializer,
    ProductAdminSerializer,
    ProductPhotoSerializer,
    ProductPhotoUploadSerializer,
    ProductSerializer,
    ProductVariantAdminSerializer,
    ProductVariantNoCostSerializer,
)
from apps.catalog.services import add_product, add_size
from apps.inventory.models import StockBalance


class CategoryViewSet(viewsets.ModelViewSet):
    queryset = Category.objects.select_related("business_unit").all()
    serializer_class = CategorySerializer
    filterset_fields = ["business_unit", "is_active"]
    search_fields = ["name"]

    def get_permissions(self):
        if self.action in {"list", "retrieve"}:
            return [IsStaffUser()]
        return [IsOwnerOrManager()]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Category.objects.none()
        return Category.objects.filter(business_unit_id__in=accessible_unit_ids(cast(User, self.request.user)))

    def perform_create(self, serializer):
        assert_unit_access(cast(User, self.request.user), serializer.validated_data["business_unit"].id)
        serializer.save()

    def perform_update(self, serializer):
        unit = serializer.validated_data.get("business_unit", serializer.instance.business_unit)
        assert_unit_access(cast(User, self.request.user), unit.id)
        serializer.save()

    def perform_destroy(self, instance):
        if instance.products.exists() or instance.children.exists():
            raise ValidationError({"detail": "Move the products and sub-categories out of it first."})
        instance.delete()


class BrandViewSet(viewsets.ModelViewSet):
    queryset = Brand.objects.all()
    serializer_class = BrandSerializer
    filterset_fields = ["business_unit", "is_active"]
    search_fields = ["name"]

    def get_permissions(self):
        if self.action in {"list", "retrieve"}:
            return [IsStaffUser()]
        return [IsOwnerOrManager()]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Brand.objects.none()
        user = cast(User, self.request.user)
        if user.role == UserRole.OWNER:
            return Brand.objects.all()
        return Brand.objects.filter(
            Q(business_unit_id__in=accessible_unit_ids(user)) | Q(business_unit__isnull=True)
        )

    def perform_create(self, serializer):
        unit = serializer.validated_data.get("business_unit")
        user = cast(User, self.request.user)
        if unit is not None:
            assert_unit_access(user, unit.id)
        elif user.role != UserRole.OWNER:
            raise PermissionDenied("Only the Owner can create global brands.")
        serializer.save()


class ProductViewSet(viewsets.ModelViewSet):
    queryset = Product.objects.select_related(
        "business_unit", "category", "brand"
    ).prefetch_related("variants__uom", "variants__stock_balance")
    filterset_fields = ["business_unit", "category", "brand", "colour", "is_published_online", "is_active"]
    search_fields = ["name", "colour", "variants__sku", "variants__barcode"]

    def get_permissions(self):
        if self.action in {"list", "retrieve"}:
            return [IsStaffUser()]
        return [IsOwnerOrManager()]

    def get_serializer_class(self):
        user = getattr(self.request, "user", None)
        if user and getattr(user, "can_view_costs_and_profit", False):
            return ProductAdminSerializer
        return ProductSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Product.objects.none()
        return self.queryset.filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )

    def perform_create(self, serializer):
        assert_unit_access(cast(User, self.request.user), serializer.validated_data["business_unit"].id)
        serializer.save()

    def perform_update(self, serializer):
        unit = serializer.validated_data.get("business_unit", serializer.instance.business_unit)
        assert_unit_access(cast(User, self.request.user), unit.id)
        serializer.save()

    @extend_schema(request=NewProductSerializer, responses={201: ProductAdminSerializer}, tags=["Catalog"])
    @action(detail=False, methods=["post"], url_path="quick-add")
    def quick_add(self, request: Request) -> Response:
        """Add a product with its sizes, prices and opening stock in one step."""
        serializer = NewProductSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = cast(User, request.user)
        assert_unit_access(user, serializer.validated_data["business_unit"].id)
        product = add_product(serializer.validated_data, actor=user)
        return self._product_response(product.id)

    @extend_schema(request=NewSizeSerializer, responses={201: ProductAdminSerializer}, tags=["Catalog"])
    @action(detail=True, methods=["post"], url_path="sizes")
    def sizes(self, request: Request, pk=None) -> Response:
        """Add one more size to a product, with its opening stock."""
        product = self.get_object()
        serializer = NewSizeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        size = serializer.validated_data
        if product.variants.filter(size_label__iexact=size["size_label"], is_active=True).exists():
            raise ValidationError({"size_label": "This product already has that size."})
        first = product.variants.select_related("uom").first()
        uom = first.uom if first else UnitOfMeasure.objects.get(code="tin", business_unit__isnull=True)
        if not uom.allow_decimal and size["quantity"] % 1:
            raise ValidationError({"quantity": "Quantities must be whole numbers."})
        add_size(product, size, uom=uom, actor=cast(User, request.user))
        return self._product_response(product.id)

    def _product_response(self, product_id) -> Response:
        product = self.get_queryset().get(id=product_id)
        data = self.get_serializer_class()(product, context=self.get_serializer_context()).data
        return Response(data, status=status.HTTP_201_CREATED)

    @extend_schema(
        request={"multipart/form-data": ProductPhotoUploadSerializer},
        responses={200: ProductPhotoSerializer},
        tags=["Catalog"],
    )
    @action(detail=True, methods=["post"], url_path="photo", parser_classes=[MultiPartParser])
    def photo(self, request: Request, pk=None) -> Response:
        """Add or replace the product's photo."""
        product = self.get_object()
        serializer = ProductPhotoUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        url = store_product_photo(serializer.validated_data["photo"])
        return self._set_photo(request, product, request.build_absolute_uri(url))

    @extend_schema(request=None, responses={200: ProductPhotoSerializer}, tags=["Catalog"])
    @photo.mapping.delete
    def remove_photo(self, request: Request, pk=None) -> Response:
        """Remove the product's photo, so the drawing shows again."""
        return self._set_photo(request, self.get_object(), "")

    def _set_photo(self, request: Request, product: Product, url: str) -> Response:
        before = product.image_url
        product.image_url = url
        product.save(update_fields=["image_url", "updated_at"])
        record_audit_event(
            actor=cast(User, request.user),
            action="product.photo_changed",
            entity_type="Product",
            entity_id=product.id,
            business_unit_id=product.business_unit_id,
            before_data={"image_url": before},
            after_data={"item": product.name, "image_url": url},
        )
        delete_stored_photo(before)
        return Response({"image_url": url})


class ProductVariantViewSet(viewsets.ModelViewSet):
    queryset = ProductVariant.objects.select_related(
        "product", "product__category", "business_unit", "uom", "stock_balance"
    )
    filterset_fields = ["business_unit", "product", "is_active"]
    search_fields = ["sku", "barcode", "size_label", "product__name"]

    def get_permissions(self):
        if self.action in {"list", "retrieve"}:
            return [IsStaffUser()]
        return [IsOwnerOrManager()]

    def get_serializer_class(self):
        user = getattr(self.request, "user", None)
        if user and getattr(user, "can_view_costs_and_profit", False):
            return ProductVariantAdminSerializer
        return ProductVariantNoCostSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return ProductVariant.objects.none()
        return self.queryset.filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )

    def perform_create(self, serializer):
        product = serializer.validated_data["product"]
        user = cast(User, self.request.user)
        assert_unit_access(user, product.business_unit_id)
        variant = serializer.save(business_unit=product.business_unit)
        StockBalance.objects.get_or_create(
            variant=variant, defaults={"business_unit": product.business_unit}
        )
        record_audit_event(
            actor=user,
            action="variant.created",
            entity_type="ProductVariant",
            entity_id=variant.id,
            business_unit_id=variant.business_unit_id,
            after_data={
                "item": f"{variant.product.name} {variant.size_label}".strip(),
                "sku": variant.sku,
                "buying_cost_kobo": variant.buying_cost_kobo,
                "retail_price_kobo": variant.retail_price_kobo,
                "wholesale_price_kobo": variant.wholesale_price_kobo,
            },
        )

    def perform_update(self, serializer):
        inst = serializer.instance
        user = cast(User, self.request.user)
        assert_unit_access(user, inst.business_unit_id)
        before = {
            "buying_cost_kobo": inst.buying_cost_kobo,
            "retail_price_kobo": inst.retail_price_kobo,
            "wholesale_price_kobo": inst.wholesale_price_kobo,
            "min_wholesale_qty": str(inst.min_wholesale_qty),
        }
        updated = serializer.save()
        after = {
            "buying_cost_kobo": updated.buying_cost_kobo,
            "retail_price_kobo": updated.retail_price_kobo,
            "wholesale_price_kobo": updated.wholesale_price_kobo,
            "min_wholesale_qty": str(updated.min_wholesale_qty),
        }
        if before != after:
            record_audit_event(
                actor=user,
                action="variant.price_updated",
                entity_type="ProductVariant",
                entity_id=updated.id,
                business_unit_id=updated.business_unit_id,
                before_data=before,
                after_data={
                    "item": f"{updated.product.name} {updated.size_label}".strip(),
                    **after,
                },
            )


class CatalogCsvExportView(APIView):
    permission_classes = [IsOwnerOrManager]

    @extend_schema(responses={200: str}, tags=["Catalog"])
    def get(self, request: Request) -> HttpResponse:
        unit_param = request.query_params.get("business_unit")
        try:
            unit_uuid = UUID(unit_param) if unit_param else None
        except ValueError as exc:
            raise ValidationError({"business_unit": "Invalid business_unit UUID."}) from exc
        if unit_uuid:
            assert_unit_access(cast(User, request.user), unit_uuid)
        csv_data = export_catalog_csv(cast(User, request.user), unit_uuid)
        response = HttpResponse(csv_data, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="kwargana-catalog.csv"'
        return response


class CatalogCsvPreviewView(APIView):
    permission_classes = [IsOwnerOrManager]

    @extend_schema(
        request=CsvImportRequestSerializer,
        responses={200: CsvImportPreviewResponseSerializer},
        tags=["Catalog"],
    )
    def post(self, request: Request) -> Response:
        serializer = CsvImportRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = preview_catalog_csv(serializer.validated_data["csv_text"], cast(User, request.user))
        return Response(result)


class CatalogCsvCommitView(APIView):
    permission_classes = [IsOwnerOrManager]

    @extend_schema(
        request=CsvImportRequestSerializer,
        responses={200: CsvImportCommitResponseSerializer},
        tags=["Catalog"],
    )
    def post(self, request: Request) -> Response:
        serializer = CsvImportRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = cast(User, request.user)
        result = commit_catalog_csv(serializer.validated_data["csv_text"], user)
        if result["error_count"] > 0:
            return Response(result, status=status.HTTP_400_BAD_REQUEST)
        record_audit_event(
            actor=user,
            action="catalog.csv_imported",
            entity_type="ProductVariant",
            after_data={
                "created_count": result["created_count"],
                "updated_count": result["updated_count"],
            },
        )
        return Response(result)
