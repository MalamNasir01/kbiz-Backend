from __future__ import annotations

import uuid

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models

from apps.business_units.models import BusinessUnit
from apps.core.utils import normalize_nigerian_phone


class UserRole(models.TextChoices):
    OWNER = "owner", "Owner"
    MANAGER = "manager", "Manager"
    CASHIER = "cashier", "Cashier"
    FARM_STAFF = "farm_staff", "Farm Staff"
    CUSTOMER = "customer", "Customer"


STAFF_ROLES = {UserRole.OWNER, UserRole.MANAGER, UserRole.CASHIER, UserRole.FARM_STAFF}


class UserManager(BaseUserManager["User"]):
    def create_user(
        self,
        username: str = "",
        password: str | None = None,
        *,
        email: str = "",
        full_name: str = "",
        role: str = UserRole.CUSTOMER,
        **extra_fields,
    ) -> User:
        if not (username or email):
            raise ValueError("A username is required.")
        if not email and "@" in username:
            email = username  # Someone who signs in with their email can still be sent alerts
        user = self.model(
            username=username,
            email=email,
            full_name=full_name.strip(),
            role=role,
            **extra_fields,
        )
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_owner(self, username: str, password: str, *, full_name: str = "Owner") -> User:
        return self.create_user(
            username=username,
            password=password,
            full_name=full_name,
            role=UserRole.OWNER,
            is_staff=True,
            is_superuser=True,
        )


class User(AbstractBaseUser, PermissionsMixin):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    username = models.CharField(max_length=254, unique=True)
    # Optional: only used to send low-stock alerts, reports and password resets
    email = models.EmailField(blank=True, default="")
    full_name = models.CharField(max_length=160)
    phone_e164 = models.CharField(max_length=20, blank=True, default="")
    role = models.CharField(max_length=20, choices=UserRole.choices, default=UserRole.CUSTOMER)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)

    # TOTP 2FA (Owner)
    is_2fa_enabled = models.BooleanField(default=False)
    totp_secret = models.CharField(max_length=64, blank=True, default="")
    pending_totp_secret = models.CharField(max_length=64, blank=True, default="")
    recovery_code_hashes = models.JSONField(default=list, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()

    USERNAME_FIELD = "username"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:
        ordering = ["full_name", "username"]
        constraints = [
            models.UniqueConstraint(
                fields=["email"], condition=~models.Q(email=""), name="unique_user_email_when_set"
            ),
        ]

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        self.username = self.username.strip().lower() or self.email
        if self.phone_e164:
            self.phone_e164 = normalize_nigerian_phone(self.phone_e164)
        self.is_staff = self.role in STAFF_ROLES
        return super().save(*args, **kwargs)

    @property
    def can_view_costs_and_profit(self) -> bool:
        return self.role in {UserRole.OWNER, UserRole.MANAGER}

    def __str__(self) -> str:
        return f"{self.full_name} <{self.username}> ({self.role})"


class UserBusinessUnitMembership(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="unit_memberships")
    business_unit = models.ForeignKey(
        BusinessUnit,
        on_delete=models.CASCADE,
        related_name="staff_memberships",
    )
    max_discount_bps = models.PositiveIntegerField(
        default=0,
        help_text="Maximum POS discount allowed for this cashier in basis points (e.g. 500 = 5.00%).",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "business_unit"],
                name="unique_user_business_unit_membership",
            ),
            models.CheckConstraint(
                condition=models.Q(max_discount_bps__lte=10000),
                name="membership_max_discount_bps_lte_10000",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} @ {self.business_unit.name}"


class LoginAttempt(models.Model):
    """DB-backed brute-force protection without requiring Redis."""

    identifier = models.CharField(max_length=128, unique=True)
    failed_count = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.identifier} ({self.failed_count})"


class CustomerProfile(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="customer_profile",
    )
    full_name = models.CharField(max_length=160)
    phone_e164 = models.CharField(max_length=20, unique=True, db_index=True)
    is_wholesale = models.BooleanField(default=False)
    default_address = models.TextField(blank=True, default="")
    state = models.CharField(max_length=80, blank=True, default="")
    area_landmark = models.CharField(max_length=160, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.full_name} ({self.phone_e164})"

    def save(self, *args, **kwargs):
        self.phone_e164 = normalize_nigerian_phone(self.phone_e164)
        return super().save(*args, **kwargs)
