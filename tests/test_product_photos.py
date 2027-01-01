from __future__ import annotations

from io import BytesIO

import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from PIL import Image, ImageFile
from rest_framework.test import APIClient

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.business_units.models import BusinessUnit, UnitOfMeasure
from apps.catalog.models import Category, Product, ProductVariant

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def product():
    call_command("seed_business_units")
    unit = BusinessUnit.objects.get(slug="paint-shop")
    category = Category.objects.create(business_unit=unit, name="Gloss")
    product = Product.objects.create(business_unit=unit, category=category, name="Gloss Red")
    for size in ("1L", "4L"):
        ProductVariant.objects.create(
            product=product,
            business_unit=unit,
            sku=f"GR-{size}",
            size_label=size,
            uom=UnitOfMeasure.objects.get(code="tin"),
            retail_price_kobo=100,
        )
    return product


def _client(role=UserRole.OWNER, unit_slug: str | None = None) -> APIClient:
    if role == UserRole.OWNER:
        user = User.objects.create_owner("owner-photo@kwargana.test", "StrongPass!2026")
    else:
        user = User.objects.create_user(
            f"{role}-photo@kwargana.test", "StrongPass!2026", full_name="Staff", role=role
        )
        UserBusinessUnitMembership.objects.create(
            user=user, business_unit=BusinessUnit.objects.get(slug=unit_slug or "paint-shop")
        )
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _photo(size=(3000, 2000), fmt="JPEG", mode="RGB", exif=None) -> SimpleUploadedFile:
    out = BytesIO()
    Image.new(mode, size, "red").save(out, fmt, **({"exif": exif} if exif else {}))
    return SimpleUploadedFile("photo", out.getvalue())


def _send(client, product, photo):
    return client.post(f"/api/v1/products/{product.id}/photo/", {"photo": photo}, format="multipart")


def _stored(url: str) -> str:
    return url.split("/media/")[1]


def test_photo_is_shrunk_turned_upright_and_loses_hidden_location(product):
    exif = Image.Exif()
    exif[0x0112] = 6  # Phone held sideways
    exif.get_ifd(0x8825)[1] = "N"  # GPS
    resp = _send(_client(), product, _photo(exif=exif))

    assert resp.status_code == 200, resp.content
    with default_storage.open(_stored(resp.json()["image_url"])) as f, Image.open(f) as img:
        assert img.format == "WEBP"
        assert img.size == (800, 1200)
        assert not img.getexif()


def test_photo_reaches_website_every_size_and_pos(product):
    client = _client()
    url = _send(client, product, _photo()).json()["image_url"]

    shop = client.get(f"/api/v1/storefront/products/{product.slug}/").json()
    assert shop["image_url"] == url
    variants = client.get("/api/v1/variants/").json()["results"]
    assert [v["image_url"] for v in variants] == [url, url]
    assert {v["image_url"] for v in client.get("/api/v1/pos/bootstrap/").json()["catalog"]} == {url}


def test_replacing_and_removing_deletes_the_old_file(product):
    client = _client()
    first = _send(client, product, _photo()).json()["image_url"]
    second = _send(client, product, _photo(fmt="PNG", mode="RGBA")).json()["image_url"]
    assert first != second
    assert not default_storage.exists(_stored(first))

    assert client.delete(f"/api/v1/products/{product.id}/photo/").json() == {"image_url": ""}
    assert not default_storage.exists(_stored(second))
    product.refresh_from_db()
    assert product.image_url == ""


@pytest.mark.parametrize(
    "bad",
    [
        SimpleUploadedFile("a.jpg", b"<script>alert(1)</script>"),
        SimpleUploadedFile("a.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>"),
        SimpleUploadedFile("a.jpg", b"x" * (5 * 1024 * 1024 + 1)),
        pytest.param(None, id="missing"),
    ],
)
def test_bad_files_are_refused_and_the_current_photo_stays(product, bad):
    client = _client()
    url = _send(client, product, _photo()).json()["image_url"]
    resp = _send(client, product, bad) if bad else client.post(f"/api/v1/products/{product.id}/photo/")
    assert resp.status_code == 400
    assert resp.json()["photo"]
    product.refresh_from_db()
    assert product.image_url == url
    assert default_storage.exists(_stored(url))


@pytest.mark.parametrize("pdf_library_loaded", [False, True])
def test_cut_off_and_oversized_pictures_are_refused(product, monkeypatch, pdf_library_loaded):
    # WeasyPrint turns this on for the whole process the first time a PDF is made
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", pdf_library_loaded)
    client = _client()
    whole = _photo().read()
    assert _send(client, product, SimpleUploadedFile("a.jpg", whole[: len(whole) // 2])).status_code == 400
    assert ImageFile.LOAD_TRUNCATED_IMAGES is pdf_library_loaded
    assert _send(client, product, _photo(size=(8000, 7000), fmt="PNG")).status_code == 400


@pytest.mark.parametrize(
    ("role", "unit", "expected"),
    [
        (UserRole.MANAGER, "paint-shop", 200),
        (UserRole.MANAGER, "poultry", 404),
        (UserRole.CASHIER, "paint-shop", 403),
    ],
)
def test_only_managers_of_that_shop_can_change_photos(product, role, unit, expected):
    assert _send(_client(role, unit), product, _photo(size=(50, 50))).status_code == expected
