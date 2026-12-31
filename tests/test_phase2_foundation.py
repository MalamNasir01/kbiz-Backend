from __future__ import annotations

from decimal import Decimal
from io import StringIO

import pyotp
import pytest
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.test import APIClient

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.audit.models import AuditLog
from apps.business_units.models import BusinessUnit, SystemSetting, UnitOfMeasure
from apps.core.utils import apply_bps, multiply_kobo, normalize_nigerian_phone


@pytest.mark.django_db
def test_healthz_and_django_admin_disabled():
    client = APIClient()
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "database": "ok"}

    # Django built-in admin must not be exposed
    assert client.get("/admin/").status_code == 404


def test_nigerian_phone_normalization_and_kobo_math():
    assert normalize_nigerian_phone("0803 123 4567") == "+2348031234567"
    assert normalize_nigerian_phone("8031234567") == "+2348031234567"
    assert normalize_nigerian_phone("+234 803-123-4567") == "+2348031234567"
    assert normalize_nigerian_phone("23408031234567") == "+2348031234567"

    with pytest.raises(ValidationError):
        normalize_nigerian_phone("12345")

    assert multiply_kobo(250000, Decimal("2.5")) == 625000
    assert apply_bps(100000, 750) == 7500


@pytest.mark.django_db
def test_create_owner_cli_one_time_only():
    out = StringIO()
    call_command(
        "create_owner",
        "--email",
        "owner@kwargana.test",
        "--full-name",
        "Alhaji Owner",
        "--password",
        "StrongPass!2026",
        stdout=out,
    )
    owner = User.objects.get(email="owner@kwargana.test")
    assert owner.role == UserRole.OWNER
    assert AuditLog.objects.filter(action="owner.bootstrapped", entity_id=str(owner.id)).exists()

    with pytest.raises(CommandError, match="already exists"):
        call_command(
            "create_owner",
            "--email",
            "owner2@kwargana.test",
            "--full-name",
            "Second Owner",
            "--password",
            "StrongPass!2026",
        )


@pytest.mark.django_db
def test_seed_business_units_and_owner_can_add_unit_dynamically():
    call_command("seed_business_units")
    slugs = set(BusinessUnit.objects.values_list("slug", flat=True))
    assert {"paint-shop", "poultry", "crop-farm"}.issubset(slugs)

    crate = UnitOfMeasure.objects.get(code="crate")
    assert crate.base_uom is not None
    assert crate.base_uom.code == "egg"
    assert crate.conversion_factor == Decimal("30.000000")

    owner = User.objects.create_owner("owner@kwargana.test", "StrongPass!2026")
    client = APIClient()
    client.force_authenticate(user=owner)

    resp = client.post(
        "/api/v1/business-units/",
        {
            "name": "Fishery",
            "description": "Catfish ponds",
            "sells_online": True,
            "enable_poultry": False,
            "enable_crops": False,
            "receipt_prefix": "FSH",
        },
        format="json",
    )
    assert resp.status_code == 201
    assert resp.json()["slug"] == "fishery"
    assert resp.json()["receipt_prefix"] == "FSH"

    # Public storefront sees active online units
    public_client = APIClient()
    pub_resp = public_client.get("/api/v1/storefront/units/")
    assert pub_resp.status_code == 200
    assert any(u["slug"] == "fishery" for u in pub_resp.json())


@pytest.mark.django_db
def test_login_rate_limiting_and_owner_2fa_flow():
    owner = User.objects.create_owner("owner2fa@kwargana.test", "StrongPass!2026")
    client = APIClient()

    # 5 failed logins trigger lockout
    for _ in range(5):
        r = client.post(
            "/api/v1/auth/login/",
            {"email": "owner2fa@kwargana.test", "password": "WrongPassword!9"},
            format="json",
        )
        assert r.status_code == 401

    locked = client.post(
        "/api/v1/auth/login/",
        {"email": "owner2fa@kwargana.test", "password": "StrongPass!2026"},
        format="json",
    )
    assert locked.status_code == 429

    # Clear lock and test full 2FA lifecycle
    from apps.accounts.models import LoginAttempt

    LoginAttempt.objects.all().delete()

    login_resp = client.post(
        "/api/v1/auth/login/",
        {"email": "owner2fa@kwargana.test", "password": "StrongPass!2026"},
        format="json",
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["status"] == "authenticated"

    setup_resp = client.post("/api/v1/auth/2fa/setup/")
    assert setup_resp.status_code == 200
    secret = setup_resp.json()["secret"]

    totp = pyotp.TOTP(secret)
    enable_resp = client.post("/api/v1/auth/2fa/enable/", {"code": totp.now()}, format="json")
    assert enable_resp.status_code == 200
    recovery_codes = enable_resp.json()["recovery_codes"]
    assert len(recovery_codes) == 8

    # Logout and re-login -> 2FA required
    assert client.post("/api/v1/auth/logout/").status_code == 200
    step1 = client.post(
        "/api/v1/auth/login/",
        {"email": "owner2fa@kwargana.test", "password": "StrongPass!2026"},
        format="json",
    )
    assert step1.status_code == 200
    assert step1.json()["status"] == "2fa_required"
    assert client.get("/api/v1/auth/me/").status_code == 403

    # Verify with recovery code (single-use)
    step2 = client.post("/api/v1/auth/2fa/verify/", {"code": recovery_codes[0]}, format="json")
    assert step2.status_code == 200
    assert step2.json()["status"] == "authenticated"
    assert client.get("/api/v1/auth/me/").status_code == 200

    # Reusing the same recovery code must fail
    client.post("/api/v1/auth/logout/")
    client.post(
        "/api/v1/auth/login/",
        {"email": "owner2fa@kwargana.test", "password": "StrongPass!2026"},
        format="json",
    )
    reuse = client.post("/api/v1/auth/2fa/verify/", {"code": recovery_codes[0]}, format="json")
    assert reuse.status_code == 401
    owner.refresh_from_db()
    assert len(owner.recovery_code_hashes) == 7


@pytest.mark.django_db
def test_password_reset_flow_prevents_enumeration():
    User.objects.create_user(
        "staff@kwargana.test", "InitialPass!2026", full_name="Staff User", role=UserRole.MANAGER
    )
    client = APIClient()

    # Unknown email still returns 200 and sends no mail
    r1 = client.post("/api/v1/auth/password-reset/request/", {"email": "nobody@kwargana.test"}, format="json")
    assert r1.status_code == 200
    assert len(mail.outbox) == 0

    # Known email sends reset instructions
    r2 = client.post("/api/v1/auth/password-reset/request/", {"email": "staff@kwargana.test"}, format="json")
    assert r2.status_code == 200
    assert len(mail.outbox) == 1
    body = mail.outbox[0].body
    uid = [line.split(": ")[1] for line in body.splitlines() if line.startswith("Reset UID:")][0]
    token = [line.split(": ")[1] for line in body.splitlines() if line.startswith("Reset Token:")][0]

    r3 = client.post(
        "/api/v1/auth/password-reset/confirm/",
        {"uid": uid, "token": token, "new_password": "BrandNewPass!2026"},
        format="json",
    )
    assert r3.status_code == 200
    r4 = client.post(
        "/api/v1/auth/login/",
        {"email": "staff@kwargana.test", "password": "BrandNewPass!2026"},
        format="json",
    )
    assert r4.status_code == 200


@pytest.mark.django_db
def test_rbac_unit_scoping_and_cashier_restrictions():
    call_command("seed_business_units")
    paint = BusinessUnit.objects.get(slug="paint-shop")
    poultry = BusinessUnit.objects.get(slug="poultry")

    manager = User.objects.create_user(
        "mgr@kwargana.test", "StrongPass!2026", full_name="Paint Manager", role=UserRole.MANAGER
    )
    cashier = User.objects.create_user(
        "cashier@kwargana.test", "StrongPass!2026", full_name="Paint Cashier", role=UserRole.CASHIER
    )
    UserBusinessUnitMembership.objects.create(user=manager, business_unit=paint)
    UserBusinessUnitMembership.objects.create(user=cashier, business_unit=paint, max_discount_bps=200)

    # Cashier only sees Paint Shop, cannot see Poultry, cannot see settings or audit logs
    c_client = APIClient()
    c_client.force_authenticate(user=cashier)
    units_resp = c_client.get("/api/v1/business-units/")
    assert units_resp.status_code == 200
    returned_ids = [u["id"] for u in units_resp.json()["results"]]
    assert returned_ids == [str(paint.id)]
    assert str(poultry.id) not in returned_ids
    assert c_client.get(f"/api/v1/business-units/{poultry.id}/").status_code == 404
    assert c_client.get("/api/v1/settings/").status_code == 403
    assert c_client.get("/api/v1/audit-logs/").status_code == 403

    me = c_client.get("/api/v1/auth/me/").json()
    assert me["can_view_costs_and_profit"] is False

    # Manager can update cashier's discount limit in Paint Shop, but NOT in Poultry
    m_client = APIClient()
    m_client.force_authenticate(user=manager)
    ok_limit = m_client.patch(
        f"/api/v1/users/{cashier.id}/discount-limit/",
        {"business_unit": str(paint.id), "max_discount_bps": 500},
        format="json",
    )
    assert ok_limit.status_code == 200
    denied_limit = m_client.patch(
        f"/api/v1/users/{cashier.id}/discount-limit/",
        {"business_unit": str(poultry.id), "max_discount_bps": 500},
        format="json",
    )
    assert denied_limit.status_code == 403


@pytest.mark.django_db
def test_audit_log_is_immutable_and_cors_rejects_unknown_origin():
    owner = User.objects.create_owner("audit@kwargana.test", "StrongPass!2026")
    client = APIClient()
    client.force_authenticate(user=owner)

    # Updating settings writes an audit log
    resp = client.patch(
        "/api/v1/settings/",
        {"tax_enabled": True, "tax_rate_bps": 750},
        format="json",
    )
    assert resp.status_code == 200
    assert SystemSetting.get_solo().tax_rate_bps == 750

    entry = AuditLog.objects.filter(action="settings.updated").first()
    assert entry is not None

    with pytest.raises(PermissionError):
        entry.action = "tampered"
        entry.save()

    with pytest.raises(PermissionError):
        entry.delete()

    # Raw SQL UPDATE/DELETE must also be rejected by the PostgreSQL trigger
    from django.db import DatabaseError, connection, transaction

    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE audit_auditlog SET action = 'tampered' WHERE id = %s", [entry.id])

    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("DELETE FROM audit_auditlog WHERE id = %s", [entry.id])

    # CORS check: allowed vs disallowed origin
    allowed = client.get("/api/v1/storefront/config/", HTTP_ORIGIN="http://localhost:5173")
    assert allowed.headers.get("Access-Control-Allow-Origin") == "http://localhost:5173"

    disallowed = client.get("/api/v1/storefront/config/", HTTP_ORIGIN="https://evil.example.com")
    assert "Access-Control-Allow-Origin" not in disallowed.headers
