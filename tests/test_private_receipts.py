from __future__ import annotations

from io import BytesIO, StringIO

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from PIL import Image
from rest_framework.test import APIClient

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.business_units.models import BusinessUnit
from apps.finance.models import Expense, ExpenseCategory

pytestmark = pytest.mark.django_db
OLD = "expense_receipts/2026/12/old.jpg"


@pytest.fixture(autouse=True)
def _storage(settings, tmp_path):
    fs = "django.core.files.storage.FileSystemStorage"
    settings.MEDIA_ROOT = tmp_path / "public"
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": fs, "OPTIONS": {"location": tmp_path / "public"}},
        "private": {"BACKEND": fs, "OPTIONS": {"location": tmp_path / "private"}},
    }
    # The field keeps the storage it was given when the app loaded
    settings_field = Expense._meta.get_field("receipt_image")
    original, settings_field.storage = settings_field.storage, storages["private"]
    yield
    settings_field.storage = original


@pytest.fixture
def paint():
    call_command("seed_business_units")
    return BusinessUnit.objects.get(slug="paint-shop")


def _client(role=None, unit_slug="paint-shop") -> APIClient:
    client = APIClient()
    if role is None:
        user = User.objects.create_owner("owner-rcpt@kwargana.test", "StrongPass!2026")
    else:
        user = User.objects.create_user(
            f"{role}-{unit_slug}@kwargana.test", "StrongPass!2026", full_name="Staff", role=role
        )
        UserBusinessUnitMembership.objects.create(
            user=user, business_unit=BusinessUnit.objects.get(slug=unit_slug)
        )
    client.force_authenticate(user=user)
    return client


def _add_expense(client, paint, fmt="PNG"):
    out = BytesIO()
    Image.new("RGB", (40, 60), "white").save(out, fmt)
    resp = client.post(
        "/api/v1/expenses/",
        {
            "business_unit": str(paint.id),
            "category": str(ExpenseCategory.objects.create(name="Fuel").id),
            "amount_kobo": 500_000,
            "receipt_image": SimpleUploadedFile("Musa salary slip.jpg", out.getvalue(), "image/jpeg"),
        },
        format="multipart",
    )
    assert resp.status_code == 201, resp.content
    return resp.json(), out.getvalue()


def test_receipt_goes_to_private_storage_and_opens_through_the_api(paint):
    client = _client()
    body, picture = _add_expense(client, paint)
    name = Expense.objects.get().receipt_image.name

    assert storages["private"].exists(name)
    assert not storages["default"].exists(name)
    assert "Musa" not in name and name.endswith(".png")
    assert body["receipt_image"] == f"http://testserver/api/v1/expenses/{body['id']}/receipt/"
    listed = client.get("/api/v1/expenses/").json()["results"][0]
    assert listed["receipt_image"] == body["receipt_image"]

    resp = client.get(body["receipt_image"])
    assert resp.status_code == 200
    assert b"".join(resp.streaming_content) == picture
    assert resp["Content-Type"] == "image/png"
    assert resp["Cache-Control"] == "private, no-store"


def test_only_staff_with_access_to_that_shop_can_open_a_receipt(paint):
    body, _ = _add_expense(_client(), paint)
    url = body["receipt_image"]
    assert APIClient().get(url).status_code == 403
    assert _client(UserRole.CASHIER).get(url).status_code == 403
    assert _client(UserRole.MANAGER, "poultry").get(url).status_code == 404
    assert _client(UserRole.MANAGER).get(url).status_code == 200


def test_expense_without_a_receipt_or_with_a_lost_file_is_not_found(paint):
    client = _client()
    body, _ = _add_expense(client, paint)
    storages["private"].delete(Expense.objects.get().receipt_image.name)
    assert client.get(body["receipt_image"]).status_code == 404
    Expense.objects.update(receipt_image="")
    assert client.get(body["receipt_image"]).status_code == 404
    assert client.get("/api/v1/expenses/").json()["results"][0]["receipt_image"] is None


def test_move_command_lists_first_then_moves_only_receipts():
    public, private = storages["default"], storages["private"]
    public.save(OLD, ContentFile(b"receipt"))
    public.save("products/a.webp", ContentFile(b"photo"))

    out = StringIO()
    call_command("move_receipts_to_private", stdout=out)
    assert OLD in out.getvalue()
    assert public.exists(OLD) and not private.exists(OLD)

    for _ in range(2):  # Running it again changes nothing
        call_command("move_receipts_to_private", "--apply", stdout=StringIO())
        assert not public.exists(OLD)
        assert private.open(OLD).read() == b"receipt"
    assert public.exists("products/a.webp")


def test_move_command_keeps_the_public_file_when_copies_differ():
    storages["default"].save(OLD, ContentFile(b"one"))
    storages["private"].save(OLD, ContentFile(b"two"))
    with pytest.raises(CommandError):
        call_command("move_receipts_to_private", "--apply", stdout=StringIO(), stderr=StringIO())
    assert storages["default"].open(OLD).read() == b"one"
