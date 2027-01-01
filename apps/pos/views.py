from __future__ import annotations

import logging
from typing import Any, cast

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.accounts.permissions import (
    IsOwnerOrManager,
    IsPosAccess,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.business_units.models import BusinessUnit, SystemSetting
from apps.catalog.models import ProductVariant
from apps.catalog.serializers import ProductVariantNoCostSerializer
from apps.pos.models import PosDevice, PosHeldSale, PosShift, ShiftStatus
from apps.pos.serializers import (
    CloseShiftRequestSerializer,
    PosBootstrapResponseSerializer,
    PosDeviceSerializer,
    PosHeldSaleSerializer,
    PosSaleRequestSerializer,
    PosSaleResponseSerializer,
    PosShiftSerializer,
    PosSyncBatchRequestSerializer,
    PosSyncBatchResponseSerializer,
)
from apps.pos.services import PosSaleLineInput, PosSaleResult, close_pos_shift, process_pos_sale
from apps.sales.serializers import PublicSaleLineSerializer

logger = logging.getLogger(__name__)


def _error_text(detail: Any) -> str:
    """Flatten DRF/Django error details into one plain sentence for the cashier."""
    if isinstance(detail, dict):
        return " ".join(_error_text(v) for v in detail.values())
    if isinstance(detail, (list, tuple)):
        return " ".join(_error_text(v) for v in detail)
    return str(detail)


def _serialize_pos_sale_result(result) -> dict:
    sale = result.sale
    return {
        "id": sale.id,
        "client_uuid": sale.client_uuid,
        "order_number": sale.order_number,
        "created": result.created,
        "conflict_count": result.conflict_count,
        "subtotal_kobo": sale.subtotal_kobo,
        "discount_kobo": sale.discount_kobo,
        "tax_kobo": sale.tax_kobo,
        "total_kobo": sale.total_kobo,
        "lines": PublicSaleLineSerializer(sale.lines.all(), many=True).data,
    }


class PosBootstrapView(APIView):
    """
    Returns everything the offline POS PWA needs after one online login.
    Physically omits all buying_cost_kobo and profit fields so zero cost data
    is ever stored in the browser's IndexedDB.
    """

    permission_classes = [IsPosAccess]

    @extend_schema(responses={200: PosBootstrapResponseSerializer}, tags=["POS"])
    def get(self, request: Request) -> Response:
        user = cast(User, request.user)
        unit_ids = accessible_unit_ids(user)
        setting = SystemSetting.get_solo()

        discount_map = dict(
            UserBusinessUnitMembership.objects.filter(user=user).values_list(
                "business_unit_id", "max_discount_bps"
            )
        )
        units_qs = BusinessUnit.objects.filter(id__in=unit_ids, is_active=True)
        units_payload = [
            {
                "id": u.id,
                "name": u.name,
                "receipt_prefix": u.receipt_prefix,
                "max_discount_bps": 10000
                if user.role in {UserRole.OWNER, UserRole.MANAGER}
                else discount_map.get(u.id, 0),
            }
            for u in units_qs
        ]
        devices = PosDevice.objects.filter(business_unit_id__in=unit_ids, is_active=True)
        open_shifts = PosShift.objects.select_related("cashier").filter(
            cashier=user, business_unit_id__in=unit_ids, status=ShiftStatus.OPEN
        )
        variants = (
            ProductVariant.objects.select_related(
                "product", "product__category", "uom", "stock_balance"
            )
            .filter(business_unit_id__in=unit_ids, is_active=True, product__is_active=True)
            .order_by("product__name", "size_label")
        )
        return Response(
            {
                "business_name": setting.business_name,
                "contact_phone": setting.contact_phone,
                "physical_address": setting.physical_address,
                "tax_enabled": setting.tax_enabled,
                "tax_rate_bps": setting.tax_rate_bps,
                "tax_label": setting.tax_label,
                "units": units_payload,
                "devices": PosDeviceSerializer(devices, many=True).data,
                "open_shifts": PosShiftSerializer(open_shifts, many=True).data,
                "catalog": ProductVariantNoCostSerializer(variants, many=True).data,
            }
        )


class PosDeviceViewSet(viewsets.ModelViewSet):
    queryset = PosDevice.objects.all()
    serializer_class = PosDeviceSerializer
    permission_classes = [IsOwnerOrManager]
    filterset_fields = ["business_unit", "is_active"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return PosDevice.objects.none()
        return PosDevice.objects.filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )

    def perform_create(self, serializer):
        assert_unit_access(cast(User, self.request.user), serializer.validated_data["business_unit"].id)
        serializer.save()


class PosShiftViewSet(viewsets.ModelViewSet):
    queryset = PosShift.objects.select_related("cashier", "business_unit", "device").all()
    serializer_class = PosShiftSerializer
    permission_classes = [IsPosAccess]
    filterset_fields = ["business_unit", "status"]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return PosShift.objects.none()
        user = cast(User, self.request.user)
        qs = self.queryset.filter(business_unit_id__in=accessible_unit_ids(user))
        if user.role == UserRole.CASHIER:
            return qs.filter(cashier=user)
        return qs

    def perform_create(self, serializer):
        user = cast(User, self.request.user)
        unit = serializer.validated_data["business_unit"]
        assert_unit_access(user, unit.id)
        if PosShift.objects.filter(cashier=user, business_unit=unit, status=ShiftStatus.OPEN).exists():
            raise ValidationError({"detail": "You already have an open shift in this business unit."})
        serializer.save(cashier=user)

    @extend_schema(
        request=CloseShiftRequestSerializer,
        responses={200: PosShiftSerializer},
        tags=["POS"],
    )
    @action(detail=True, methods=["post"], url_path="close")
    def close(self, request: Request, pk=None) -> Response:
        shift = self.get_object()
        user = cast(User, request.user)
        if user.role == UserRole.CASHIER and shift.cashier_id != user.id:
            raise PermissionDenied("You can only close your own shift.")
        assert_unit_access(user, shift.business_unit_id)
        serializer = CloseShiftRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        closed = close_pos_shift(
            shift,
            counted_cash_kobo=serializer.validated_data["counted_cash_kobo"],
            closing_note=serializer.validated_data["closing_note"],
            actor=user,
        )
        return Response(PosShiftSerializer(closed).data)


class PosHeldSaleViewSet(viewsets.ModelViewSet):
    queryset = PosHeldSale.objects.all()
    serializer_class = PosHeldSaleSerializer
    permission_classes = [IsPosAccess]
    filterset_fields = ["business_unit"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return PosHeldSale.objects.none()
        user = cast(User, self.request.user)
        qs = PosHeldSale.objects.filter(business_unit_id__in=accessible_unit_ids(user))
        if user.role == UserRole.CASHIER:
            return qs.filter(cashier=user)
        return qs

    def perform_create(self, serializer):
        user = cast(User, self.request.user)
        assert_unit_access(user, serializer.validated_data["business_unit"].id)
        serializer.save(cashier=user)


class PosSaleCreateView(APIView):
    permission_classes = [IsPosAccess]

    @extend_schema(
        request=PosSaleRequestSerializer,
        responses={201: PosSaleResponseSerializer},
        tags=["POS"],
    )
    def post(self, request: Request) -> Response:
        serializer = PosSaleRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        result = process_pos_sale(
            business_unit_id=d["business_unit"],
            items=[
                PosSaleLineInput(
                    variant_id=i["variant_id"],
                    qty=i["qty"],
                    force_wholesale=i["force_wholesale"],
                )
                for i in d["items"]
            ],
            payment_method=d["payment_method"],
            actor=cast(User, request.user),
            client_uuid=d["client_uuid"],
            discount_kobo=d["discount_kobo"],
            customer_id=d["customer_id"],
            customer_name=d["customer_name"],
            shift_id=d["shift_id"],
            device_code=d["device_code"],
            offline_receipt_number=d["offline_receipt_number"],
            is_offline_sale=d["is_offline_sale"],
            offline_occurred_at=d["offline_occurred_at"],
            payment_reference=d["payment_reference"],
        )
        code = status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
        return Response(_serialize_pos_sale_result(result), status=code)


class PosOfflineSyncView(APIView):
    """
    Save a batch of offline sales, each on its own: a sale the server cannot accept is
    listed in `rejected` with the reason, and never stops the sales queued behind it.
    """

    permission_classes = [IsPosAccess]

    @extend_schema(
        request=PosSyncBatchRequestSerializer,
        responses={200: PosSyncBatchResponseSerializer},
        tags=["POS"],
    )
    def post(self, request: Request) -> Response:
        sales = request.data.get("sales") if isinstance(request.data, dict) else None
        if not isinstance(sales, list) or not sales:
            raise ValidationError({"sales": ["Send a list with at least one sale."]})
        user = cast(User, request.user)
        results = []
        rejected = []
        for raw in sales:
            try:
                results.append(_serialize_pos_sale_result(self._save_one(raw, user)))
            except (APIException, DjangoValidationError) as exc:
                detail = exc.detail if isinstance(exc, APIException) else exc.messages
                rejected.append(self._rejection(raw, _error_text(detail)))
            except Exception:
                logger.exception("POS sync could not save a sale")
                rejected.append(
                    self._rejection(raw, "The server could not save this sale. It will be tried again.")
                )
        return Response({"synced_at": timezone.now(), "results": results, "rejected": rejected})

    @staticmethod
    def _rejection(raw: Any, detail: str) -> dict[str, str]:
        client_uuid = raw.get("client_uuid", "") if isinstance(raw, dict) else ""
        return {"client_uuid": str(client_uuid), "detail": detail}

    @staticmethod
    def _save_one(raw: Any, user: User) -> PosSaleResult:
        serializer = PosSaleRequestSerializer(data=raw)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        return process_pos_sale(
            business_unit_id=d["business_unit"],
            items=[
                PosSaleLineInput(
                    variant_id=i["variant_id"],
                    qty=i["qty"],
                    force_wholesale=i["force_wholesale"],
                )
                for i in d["items"]
            ],
            payment_method=d["payment_method"],
            actor=user,
            client_uuid=d["client_uuid"],
            discount_kobo=d["discount_kobo"],
            customer_id=d["customer_id"],
            customer_name=d["customer_name"],
            shift_id=d["shift_id"],
            device_code=d["device_code"],
            offline_receipt_number=d["offline_receipt_number"],
            is_offline_sale=True,
            offline_occurred_at=d["offline_occurred_at"],
            payment_reference=d["payment_reference"],
        )
