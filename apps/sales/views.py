from __future__ import annotations

from typing import cast

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Min, Prefetch
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import CustomerProfile, User
from apps.accounts.permissions import (
    IsCustomer,
    IsOwner,
    IsOwnerOrManager,
    IsPosAccess,
    IsStaffUser,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.accounts.serializers import CustomerSelfProfileSerializer
from apps.catalog.models import Product, ProductVariant
from apps.core.utils import normalize_nigerian_phone
from apps.sales.documents import (
    build_receipt_payload,
    render_html_to_pdf_bytes,
    render_invoice_html,
)
from apps.sales.models import DeliveryZone, Sale
from apps.sales.serializers import (
    AdminOrderSerializer,
    DeliveryZoneSerializer,
    OrderTransitionRequestSerializer,
    PaymentSerializer,
    PublicOrderSummarySerializer,
    ReceiptResponseSerializer,
    RecordPaymentRequestSerializer,
    RecordRefundRequestSerializer,
    RefundSerializer,
    StorefrontCheckoutRequestSerializer,
    StorefrontCheckoutResponseSerializer,
    StorefrontProductSerializer,
    UpdateDeliveryFeeSerializer,
)
from apps.sales.services import (
    CheckoutItemInput,
    RefundLineInput,
    create_website_checkout,
    record_sale_payment,
    record_sale_refund,
    transition_order_status,
    update_order_delivery_fee,
)


class DeliveryZoneViewSet(viewsets.ModelViewSet):
    queryset = DeliveryZone.objects.all()
    serializer_class = DeliveryZoneSerializer

    def get_permissions(self):
        if self.action in {"list", "retrieve"}:
            return [IsStaffUser()]
        return [IsOwner()]


class PublicDeliveryZoneListView(generics.ListAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = DeliveryZoneSerializer
    pagination_class = None

    def get_queryset(self):
        return DeliveryZone.objects.filter(is_active=True)


@extend_schema(
    parameters=[
        OpenApiParameter("business_unit", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("category", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("brand", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("colour", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("size", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("ordering", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
    ]
)
class StorefrontProductListView(generics.ListAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = StorefrontProductSerializer
    search_fields = ["name", "description", "colour", "variants__sku"]

    def get_queryset(self):
        active_variants = ProductVariant.objects.filter(is_active=True).select_related(
            "uom", "stock_balance"
        )
        qs = (
            Product.objects.filter(
                is_active=True,
                is_published_online=True,
                business_unit__is_active=True,
                business_unit__sells_online=True,
            )
            .select_related("business_unit", "category", "brand")
            .prefetch_related(Prefetch("variants", queryset=active_variants))
            .annotate(min_price=Min("variants__retail_price_kobo"))
            .distinct()
        )
        params = self.request.query_params
        if unit := params.get("business_unit"):
            qs = qs.filter(business_unit__slug=unit)
        if category := params.get("category"):
            qs = qs.filter(category__slug=category)
        if brand := params.get("brand"):
            qs = qs.filter(brand__slug=brand)
        if colour := params.get("colour"):
            qs = qs.filter(colour__iexact=colour)
        if size := params.get("size"):
            qs = qs.filter(variants__size_label__iexact=size)

        ordering = params.get("ordering")
        if ordering == "price":
            qs = qs.order_by("min_price", "name")
        elif ordering == "-price":
            qs = qs.order_by("-min_price", "name")
        elif ordering == "-created_at":
            qs = qs.order_by("-created_at")
        else:
            qs = qs.order_by("name")
        return qs


class StorefrontProductDetailView(generics.RetrieveAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = StorefrontProductSerializer
    lookup_field = "slug"

    def get_queryset(self):
        active_variants = ProductVariant.objects.filter(is_active=True).select_related(
            "uom", "stock_balance"
        )
        return (
            Product.objects.filter(
                is_active=True,
                is_published_online=True,
                business_unit__is_active=True,
                business_unit__sells_online=True,
            )
            .select_related("business_unit", "category", "brand")
            .prefetch_related(Prefetch("variants", queryset=active_variants))
        )


class StorefrontCheckoutView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        request=StorefrontCheckoutRequestSerializer,
        responses={201: StorefrontCheckoutResponseSerializer},
        tags=["Storefront"],
    )
    def post(self, request: Request) -> Response:
        serializer = StorefrontCheckoutRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        result = create_website_checkout(
            customer_name=data["customer_name"],
            customer_phone=data["customer_phone"],
            delivery_address=data["delivery_address"],
            delivery_state=data["delivery_state"],
            delivery_area=data["delivery_area"],
            delivery_note=data.get("delivery_note", ""),
            items=[
                CheckoutItemInput(variant_id=i["variant_id"], qty=i["qty"]) for i in data["items"]
            ],
            user=request.user if request.user.is_authenticated else None,
        )
        return Response(
            {
                "checkout_group_id": result.checkout_group_id,
                "whatsapp_url": result.whatsapp_url,
                "orders": PublicOrderSummarySerializer(result.orders, many=True).data,
            },
            status=status.HTTP_201_CREATED,
        )


class StorefrontOrderTrackView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(
        parameters=[
            OpenApiParameter("order_number", OpenApiTypes.STR, OpenApiParameter.QUERY, required=True),
            OpenApiParameter("phone", OpenApiTypes.STR, OpenApiParameter.QUERY, required=True),
        ],
        responses={200: PublicOrderSummarySerializer},
        tags=["Storefront"],
    )
    def get(self, request: Request) -> Response:
        order_number = (request.query_params.get("order_number") or "").strip().upper()
        phone = (request.query_params.get("phone") or "").strip()
        if not order_number or not phone:
            return Response(
                {"detail": "Both order_number and phone are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            phone_e164 = normalize_nigerian_phone(phone)
        except DjangoValidationError:
            return Response({"detail": "Order not found."}, status=status.HTTP_404_NOT_FOUND)

        sale = (
            Sale.objects.select_related("business_unit")
            .prefetch_related("lines")
            .filter(order_number=order_number, customer_phone_e164=phone_e164)
            .first()
        )
        if not sale:
            return Response({"detail": "Order not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(PublicOrderSummarySerializer(sale).data)


class CustomerOwnOrdersView(generics.ListAPIView):
    permission_classes = [IsCustomer]
    serializer_class = PublicOrderSummarySerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Sale.objects.none()
        user = cast(User, self.request.user)
        profile = getattr(user, "customer_profile", None)
        if not profile:
            return Sale.objects.none()
        return (
            Sale.objects.select_related("business_unit")
            .prefetch_related("lines")
            .filter(customer=profile)
            .order_by("-created_at")
        )


class CustomerOwnProfileView(APIView):
    permission_classes = [IsCustomer]

    def _get_or_create_profile(self, user: User) -> CustomerProfile:
        profile, _ = CustomerProfile.objects.get_or_create(
            user=user,
            defaults={
                "full_name": user.full_name or user.username,
                "phone_e164": user.phone_e164 or "+2348000000000",
            },
        )
        return profile

    @extend_schema(responses={200: CustomerSelfProfileSerializer}, tags=["Storefront"])
    def get(self, request: Request) -> Response:
        profile = self._get_or_create_profile(cast(User, request.user))
        return Response(CustomerSelfProfileSerializer(profile).data)

    @extend_schema(
        request=CustomerSelfProfileSerializer,
        responses={200: CustomerSelfProfileSerializer},
        tags=["Storefront"],
    )
    def patch(self, request: Request) -> Response:
        profile = self._get_or_create_profile(cast(User, request.user))
        serializer = CustomerSelfProfileSerializer(profile, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class AdminOrderViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Sale.objects.select_related("business_unit", "customer").prefetch_related(
        "lines", "payments", "refunds__lines"
    )
    serializer_class = AdminOrderSerializer
    permission_classes = [IsOwnerOrManager]
    filterset_fields = ["business_unit", "channel", "status", "payment_status"]
    search_fields = ["order_number", "customer_name", "customer_phone_e164"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Sale.objects.none()
        return self.queryset.filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )

    @extend_schema(
        request=UpdateDeliveryFeeSerializer,
        responses={200: AdminOrderSerializer},
        tags=["Orders"],
    )
    @action(detail=True, methods=["patch"], url_path="delivery-fee")
    def set_delivery_fee(self, request: Request, pk=None) -> Response:
        sale = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, sale.business_unit_id)
        serializer = UpdateDeliveryFeeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        updated = update_order_delivery_fee(
            sale, serializer.validated_data["delivery_fee_kobo"], actor=user
        )
        return Response(AdminOrderSerializer(updated).data)

    @extend_schema(
        request=OrderTransitionRequestSerializer,
        responses={200: AdminOrderSerializer},
        tags=["Orders"],
    )
    @action(detail=True, methods=["post"], url_path="transition")
    def transition(self, request: Request, pk=None) -> Response:
        sale = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, sale.business_unit_id)
        serializer = OrderTransitionRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        updated = transition_order_status(
            sale,
            serializer.validated_data["status"],
            actor=user,
            return_to_stock=serializer.validated_data["return_to_stock"],
            reason=serializer.validated_data["reason"],
        )
        return Response(AdminOrderSerializer(updated).data)

    @extend_schema(
        request=RecordPaymentRequestSerializer,
        responses={201: PaymentSerializer},
        tags=["Orders"],
    )
    @action(detail=True, methods=["post"], url_path="payments")
    def payments(self, request: Request, pk=None) -> Response:
        sale = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, sale.business_unit_id)
        serializer = RecordPaymentRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payment = record_sale_payment(
            sale,
            method=serializer.validated_data["method"],
            amount_kobo=serializer.validated_data["amount_kobo"],
            actor=user,
            reference=serializer.validated_data["reference"],
        )
        return Response(PaymentSerializer(payment).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        request=RecordRefundRequestSerializer,
        responses={201: RefundSerializer},
        tags=["Orders"],
    )
    @action(detail=True, methods=["post"], url_path="refunds")
    def refunds(self, request: Request, pk=None) -> Response:
        sale = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, sale.business_unit_id)
        serializer = RecordRefundRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        refund = record_sale_refund(
            sale,
            lines=[
                RefundLineInput(
                    sale_line_id=line["sale_line_id"],
                    qty_refunded=line["qty_refunded"],
                    refund_amount_kobo=line["refund_amount_kobo"],
                    return_to_stock=line["return_to_stock"],
                )
                for line in serializer.validated_data["lines"]
            ],
            method=serializer.validated_data["method"],
            reason=serializer.validated_data["reason"],
            actor=user,
            is_void=serializer.validated_data["is_void"],
        )
        return Response(RefundSerializer(refund).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=None, responses={200: ReceiptResponseSerializer}, tags=["Orders"])
    @action(
        detail=True,
        methods=["post"],
        url_path="receipt",
        permission_classes=[IsPosAccess],
    )
    def receipt(self, request: Request, pk=None) -> Response:
        sale = self.get_object()
        assert_unit_access(cast(User, request.user), sale.business_unit_id)
        payload = build_receipt_payload(sale, increment_print_count=True)
        return Response(payload)

    @extend_schema(responses={200: OpenApiTypes.BINARY}, tags=["Orders"])
    @action(detail=True, methods=["get"], url_path="invoice.pdf")
    def invoice_pdf(self, request: Request, pk=None) -> HttpResponse:
        sale = self.get_object()
        assert_unit_access(cast(User, request.user), sale.business_unit_id)
        html = render_invoice_html(sale)
        pdf_bytes = render_html_to_pdf_bytes(html)
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="{sale.invoice_number}.pdf"'
        return resp
