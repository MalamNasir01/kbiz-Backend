from __future__ import annotations

from typing import cast

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import transaction
from django.middleware.csrf import get_token
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import (
    CustomerProfile,
    User,
    UserBusinessUnitMembership,
    UserRole,
)
from apps.accounts.permissions import (
    IsOwner,
    IsOwnerOrManager,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.accounts.serializers import (
    AssignUnitsSerializer,
    CashierDiscountLimitSerializer,
    CustomerProfileSerializer,
    LoginRequestSerializer,
    LoginResponseSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    StaffUserCreateSerializer,
    StaffUserUpdateSerializer,
    StatusMessageSerializer,
    TwoFactorCodeSerializer,
    TwoFactorDisableSerializer,
    TwoFactorEnableResponseSerializer,
    TwoFactorSetupResponseSerializer,
    UserMeSerializer,
)
from apps.accounts.services import (
    clear_failed_logins,
    consume_recovery_code,
    generate_recovery_codes,
    generate_totp_setup,
    is_login_locked,
    record_failed_login,
    verify_totp_code,
)
from apps.audit.services import record_audit_event
from apps.business_units.models import BusinessUnit
from apps.core.middleware import extract_client_ip

PENDING_2FA_SESSION_KEY = "kbiz_pending_2fa_user_id"


class CsrfTokenView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(responses={200: StatusMessageSerializer}, tags=["Auth"])
    def get(self, request: Request) -> Response:
        get_token(request)
        return Response({"status": "ok"})


class LoginView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        request=LoginRequestSerializer,
        responses={200: LoginResponseSerializer},
        tags=["Auth"],
    )
    def post(self, request: Request) -> Response:
        serializer = LoginRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        username = serializer.validated_data["username"].strip().lower()
        password = serializer.validated_data["password"]
        totp_code = serializer.validated_data.get("totp_code", "").strip()
        ip_address = extract_client_ip(request)

        locked, remaining_seconds = is_login_locked(username, ip_address)
        if locked:
            return Response(
                {
                    "detail": f"Too many failed login attempts. Try again in {remaining_seconds} seconds."
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        user = authenticate(request, username=username, password=password)
        if user is None or not user.is_active:
            record_failed_login(username, ip_address)
            return Response(
                {"detail": "Wrong username or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        clear_failed_logins(username, ip_address)

        if user.is_2fa_enabled:
            if not totp_code:
                request.session[PENDING_2FA_SESSION_KEY] = str(user.id)
                return Response({"status": "2fa_required", "user": None})
            if not (verify_totp_code(user.totp_secret, totp_code) or consume_recovery_code(user, totp_code)):
                record_failed_login(username, ip_address)
                return Response(
                    {"detail": "Invalid two-factor authentication code."},
                    status=status.HTTP_401_UNAUTHORIZED,
                )

        request.session.pop(PENDING_2FA_SESSION_KEY, None)
        login(request, user)
        if (
            user.role == UserRole.OWNER
            and getattr(settings, "REQUIRE_OWNER_2FA", False)
            and not user.is_2fa_enabled
        ):
            return Response(
                {"status": "2fa_setup_required", "user": UserMeSerializer(user).data}
            )
        return Response({"status": "authenticated", "user": UserMeSerializer(user).data})


class TwoFactorVerifyLoginView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        request=TwoFactorCodeSerializer,
        responses={200: LoginResponseSerializer},
        tags=["Auth"],
    )
    def post(self, request: Request) -> Response:
        serializer = TwoFactorCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pending_id = request.session.get(PENDING_2FA_SESSION_KEY)
        if not pending_id:
            return Response(
                {"detail": "No pending two-factor challenge found. Please log in again."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        user = User.objects.filter(id=pending_id, is_active=True).first()
        if user is None or not user.is_2fa_enabled:
            request.session.pop(PENDING_2FA_SESSION_KEY, None)
            return Response({"detail": "Invalid login session."}, status=status.HTTP_400_BAD_REQUEST)

        code = serializer.validated_data["code"]
        ip_address = extract_client_ip(request)
        locked, remaining_seconds = is_login_locked(user.username, ip_address)
        if locked:
            return Response(
                {
                    "detail": f"Too many failed login attempts. Try again in {remaining_seconds} seconds."
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        if not (verify_totp_code(user.totp_secret, code) or consume_recovery_code(user, code)):
            record_failed_login(user.username, ip_address)
            return Response(
                {"detail": "Invalid two-factor authentication code."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        clear_failed_logins(user.username, ip_address)
        request.session.pop(PENDING_2FA_SESSION_KEY, None)
        login(request, user)
        return Response({"status": "authenticated", "user": UserMeSerializer(user).data})


class TwoFactorSetupView(APIView):
    permission_classes = [IsOwner]

    @extend_schema(request=None, responses={200: TwoFactorSetupResponseSerializer}, tags=["Auth"])
    def post(self, request: Request) -> Response:
        user = cast(User, request.user)
        secret, uri, qr_data_uri = generate_totp_setup(user)
        return Response(
            {
                "secret": secret,
                "provisioning_uri": uri,
                "qr_code_data_uri": qr_data_uri,
            }
        )


class TwoFactorEnableView(APIView):
    permission_classes = [IsOwner]

    @extend_schema(
        request=TwoFactorCodeSerializer,
        responses={200: TwoFactorEnableResponseSerializer},
        tags=["Auth"],
    )
    def post(self, request: Request) -> Response:
        serializer = TwoFactorCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = cast(User, request.user)
        if not user.pending_totp_secret:
            raise ValidationError({"detail": "Run 2FA setup before enabling."})
        if not verify_totp_code(user.pending_totp_secret, serializer.validated_data["code"]):
            return Response(
                {"detail": "Invalid verification code."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        plaintext_codes, hashed_codes = generate_recovery_codes()
        user.totp_secret = user.pending_totp_secret
        user.pending_totp_secret = ""
        user.is_2fa_enabled = True
        user.recovery_code_hashes = hashed_codes
        user.save(
            update_fields=[
                "totp_secret",
                "pending_totp_secret",
                "is_2fa_enabled",
                "recovery_code_hashes",
                "updated_at",
            ]
        )
        record_audit_event(
            actor=user,
            action="auth.2fa_enabled",
            entity_type="User",
            entity_id=user.id,
        )
        return Response({"status": "enabled", "recovery_codes": plaintext_codes})


class TwoFactorDisableView(APIView):
    permission_classes = [IsOwner]

    @extend_schema(
        request=TwoFactorDisableSerializer,
        responses={200: StatusMessageSerializer},
        tags=["Auth"],
    )
    def post(self, request: Request) -> Response:
        serializer = TwoFactorDisableSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = cast(User, request.user)
        if not user.check_password(serializer.validated_data["password"]):
            return Response({"detail": "Incorrect password."}, status=status.HTTP_400_BAD_REQUEST)
        code = serializer.validated_data["code"]
        if not (verify_totp_code(user.totp_secret, code) or consume_recovery_code(user, code)):
            return Response({"detail": "Invalid 2FA code."}, status=status.HTTP_400_BAD_REQUEST)

        user.is_2fa_enabled = False
        user.totp_secret = ""
        user.pending_totp_secret = ""
        user.recovery_code_hashes = []
        user.save(
            update_fields=[
                "is_2fa_enabled",
                "totp_secret",
                "pending_totp_secret",
                "recovery_code_hashes",
                "updated_at",
            ]
        )
        record_audit_event(
            actor=user,
            action="auth.2fa_disabled",
            entity_type="User",
            entity_id=user.id,
        )
        return Response({"status": "disabled"})


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={200: StatusMessageSerializer}, tags=["Auth"])
    def post(self, request: Request) -> Response:
        logout(request)
        return Response({"status": "logged_out"})


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: UserMeSerializer}, tags=["Auth"])
    def get(self, request: Request) -> Response:
        current = cast(User, request.user)
        user = User.objects.prefetch_related("unit_memberships__business_unit").get(
            id=current.id
        )
        return Response(UserMeSerializer(user).data)


class PasswordResetRequestView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        request=PasswordResetRequestSerializer,
        responses={200: StatusMessageSerializer},
        tags=["Auth"],
    )
    def post(self, request: Request) -> Response:
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"].strip().lower()
        user = User.objects.filter(email=email, is_active=True).first()
        if user:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            send_mail(
                subject="Kwargana Biz Enterprise — Password Reset",
                message=(
                    "A password reset was requested for your account.\n\n"
                    f"Reset UID: {uid}\n"
                    f"Reset Token: {token}\n\n"
                    "If you did not request this, you can safely ignore this email."
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[user.email],
                fail_silently=False,
            )
        # Always return generic 200 to prevent account enumeration
        return Response(
            {
                "status": "ok",
                "detail": "If an active account matches that email, reset instructions have been sent.",
            }
        )


class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        request=PasswordResetConfirmSerializer,
        responses={200: StatusMessageSerializer},
        tags=["Auth"],
    )
    def post(self, request: Request) -> Response:
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            uid = force_str(urlsafe_base64_decode(serializer.validated_data["uid"]))
            user = User.objects.get(pk=uid, is_active=True)
        except (ValueError, TypeError, OverflowError, User.DoesNotExist):
            return Response(
                {"detail": "Invalid or expired password reset link."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not default_token_generator.check_token(user, serializer.validated_data["token"]):
            return Response(
                {"detail": "Invalid or expired password reset link."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password", "updated_at"])
        record_audit_event(
            actor=user,
            action="auth.password_reset_completed",
            entity_type="User",
            entity_id=user.id,
        )
        return Response({"status": "password_reset"})


class StaffUserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.prefetch_related("unit_memberships__business_unit").all()

    def get_permissions(self):
        if self.action in {"list", "retrieve", "set_discount_limit"}:
            return [IsOwnerOrManager()]
        return [IsOwner()]

    def get_serializer_class(self):
        if self.action == "create":
            return StaffUserCreateSerializer
        if self.action in {"update", "partial_update"}:
            return StaffUserUpdateSerializer
        return UserMeSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return User.objects.none()
        user = self.request.user
        qs = super().get_queryset()
        if user.role == UserRole.OWNER:
            return qs
        unit_ids = accessible_unit_ids(user)
        return qs.filter(unit_memberships__business_unit_id__in=unit_ids).distinct()

    def perform_create(self, serializer):
        created = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="user.created",
            entity_type="User",
            entity_id=created.id,
            after_data={"username": created.username, "role": created.role, "is_active": created.is_active},
        )

    def perform_update(self, serializer):
        before = {
            "role": serializer.instance.role,
            "is_active": serializer.instance.is_active,
            "full_name": serializer.instance.full_name,
        }
        updated = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="user.updated",
            entity_type="User",
            entity_id=updated.id,
            before_data=before,
            after_data={
                "staff": updated.username,
                "role": updated.role,
                "is_active": updated.is_active,
                "full_name": updated.full_name,
            },
        )

    @extend_schema(request=AssignUnitsSerializer, responses={200: UserMeSerializer}, tags=["Staff"])
    @action(detail=True, methods=["put"], url_path="units", permission_classes=[IsOwner])
    def assign_units(self, request: Request, pk=None) -> Response:
        target_user = self.get_object()
        serializer = AssignUnitsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        items = serializer.validated_data["memberships"]

        unit_ids = [item["business_unit"] for item in items]
        existing_units = set(BusinessUnit.objects.filter(id__in=unit_ids).values_list("id", flat=True))
        missing = [str(uid) for uid in unit_ids if uid not in existing_units]
        if missing:
            raise ValidationError({"memberships": f"Unknown business unit(s): {', '.join(missing)}"})

        before = list(
            target_user.unit_memberships.values("business_unit_id", "max_discount_bps")
        )
        with transaction.atomic():
            target_user.unit_memberships.all().delete()
            for item in items:
                UserBusinessUnitMembership.objects.create(
                    user=target_user,
                    business_unit_id=item["business_unit"],
                    max_discount_bps=item["max_discount_bps"],
                )
        after = list(
            target_user.unit_memberships.values("business_unit_id", "max_discount_bps")
        )
        record_audit_event(
            actor=request.user,
            action="user.units_updated",
            entity_type="User",
            entity_id=target_user.id,
            before_data={"memberships": [{k: str(v) for k, v in row.items()} for row in before]},
            after_data={
                "staff": target_user.username,
                "memberships": [{k: str(v) for k, v in row.items()} for row in after],
            },
        )
        target_user.refresh_from_db()
        return Response(UserMeSerializer(target_user).data)

    @extend_schema(
        request=CashierDiscountLimitSerializer,
        responses={200: UserMeSerializer},
        tags=["Staff"],
    )
    @action(
        detail=True,
        methods=["patch"],
        url_path="discount-limit",
        permission_classes=[IsOwnerOrManager],
    )
    def set_discount_limit(self, request: Request, pk=None) -> Response:
        target_user = self.get_object()
        if target_user.role != UserRole.CASHIER:
            raise ValidationError({"detail": "Discount limits apply to cashiers."})
        serializer = CashierDiscountLimitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        unit_id = serializer.validated_data["business_unit"]
        assert_unit_access(cast(User, request.user), unit_id)

        membership = UserBusinessUnitMembership.objects.filter(
            user=target_user, business_unit_id=unit_id
        ).first()
        if not membership:
            raise PermissionDenied("This cashier is not assigned to the selected business unit.")

        before_bps = membership.max_discount_bps
        membership.max_discount_bps = serializer.validated_data["max_discount_bps"]
        membership.save(update_fields=["max_discount_bps", "updated_at"])
        record_audit_event(
            actor=request.user,
            action="cashier.discount_limit_updated",
            entity_type="UserBusinessUnitMembership",
            entity_id=membership.id,
            business_unit_id=unit_id,
            before_data={"max_discount_bps": before_bps},
            after_data={
                "staff": target_user.username,
                "max_discount_bps": membership.max_discount_bps,
            },
        )
        target_user.refresh_from_db()
        return Response(UserMeSerializer(target_user).data)


class CustomerProfileViewSet(viewsets.ModelViewSet):
    queryset = CustomerProfile.objects.all()
    serializer_class = CustomerProfileSerializer
    permission_classes = [IsOwnerOrManager]
    search_fields = ["full_name", "phone_e164", "state", "area_landmark"]
    filterset_fields = ["is_wholesale", "state"]

    def perform_update(self, serializer):
        before = {"is_wholesale": serializer.instance.is_wholesale}
        updated = serializer.save()
        if before["is_wholesale"] != updated.is_wholesale:
            record_audit_event(
                actor=self.request.user,
                action="customer.wholesale_status_updated",
                entity_type="CustomerProfile",
                entity_id=updated.id,
                before_data=before,
                after_data={"customer": updated.full_name, "is_wholesale": updated.is_wholesale},
            )
