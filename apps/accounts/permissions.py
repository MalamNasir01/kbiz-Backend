from __future__ import annotations

from uuid import UUID

from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

from apps.accounts.models import STAFF_ROLES, User, UserBusinessUnitMembership, UserRole
from apps.business_units.models import BusinessUnit


def accessible_unit_ids(user: User) -> set[UUID]:
    if not user or not user.is_authenticated:
        return set()
    if user.role == UserRole.OWNER:
        return set(BusinessUnit.objects.values_list("id", flat=True))
    if user.role in STAFF_ROLES:
        return set(
            UserBusinessUnitMembership.objects.filter(user=user).values_list(
                "business_unit_id", flat=True
            )
        )
    return set()


def assert_unit_access(user: User, business_unit_id: UUID | str) -> None:
    target = UUID(str(business_unit_id))
    if user.role == UserRole.OWNER:
        return
    if target not in accessible_unit_ids(user):
        raise PermissionDenied("You do not have access to this business unit.")


class IsOwner(BasePermission):
    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role == UserRole.OWNER
        )


class IsOwnerOrManager(BasePermission):
    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in {UserRole.OWNER, UserRole.MANAGER}
        )


class IsStaffUser(BasePermission):
    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in STAFF_ROLES
        )


class IsPosAccess(BasePermission):
    """Owner, Manager, or Cashier (Farm Staff and Customers are denied)."""

    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in {UserRole.OWNER, UserRole.MANAGER, UserRole.CASHIER}
        )


class IsFarmAccess(BasePermission):
    """Owner, Manager, or Farm Staff (Cashiers and Customers are denied)."""

    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in {UserRole.OWNER, UserRole.MANAGER, UserRole.FARM_STAFF}
        )


class IsCustomer(BasePermission):
    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role == UserRole.CUSTOMER
        )
