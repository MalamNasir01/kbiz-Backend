import importlib

import pytest
from django.apps import apps as django_apps
from rest_framework.test import APIClient

from apps.accounts.models import User, UserRole
from apps.reports.services import _daily_report_recipients

PASSWORD = "StrongPass!2026"
LOGIN = "/api/v1/auth/login/"


@pytest.fixture
def owner(db):
    return User.objects.create_owner("owner", PASSWORD)


def test_signs_in_with_a_plain_username_in_any_case(owner):
    for typed in ("owner", "Owner", " OWNER "):
        r = APIClient().post(LOGIN, {"username": typed, "password": PASSWORD}, format="json")
        assert r.status_code == 200, r.content
        assert r.json()["user"]["username"] == "owner"
    assert APIClient().post(LOGIN, {"username": "owner", "password": "no"}, format="json").status_code == 401


@pytest.mark.django_db
def test_people_who_had_an_email_keep_it_as_their_username():
    user = User.objects.create_user(email="Musa@kwargana.test", password=PASSWORD, role=UserRole.CASHIER)
    User.objects.filter(pk=user.pk).update(username="changed")
    migration = importlib.import_module("apps.accounts.migrations.0002_username_login")
    migration.email_becomes_username(django_apps, None)
    for field in ("username", "email"):  # "email" is what a saved older POS page sends
        r = APIClient().post(LOGIN, {field: "musa@kwargana.test", "password": PASSWORD}, format="json")
        assert r.status_code == 200, r.content


def test_owner_adds_staff_by_username_only(owner):
    client = APIClient()
    client.force_authenticate(owner)
    body = {"full_name": "Store Keeper", "role": "cashier", "password": PASSWORD}
    for name in ("Storekeeper", "second"):  # two people without an email must not clash
        assert client.post("/api/v1/users/", {**body, "username": name}, format="json").status_code == 201
    r = client.post("/api/v1/users/", {**body, "username": "STOREKEEPER"}, format="json")
    assert r.status_code == 400 and "already taken" in str(r.json())
    assert client.post("/api/v1/users/", {**body, "username": "two words"}, format="json").status_code == 400
    r = APIClient().post(LOGIN, {"username": "storekeeper", "password": PASSWORD}, format="json")
    assert r.status_code == 200


def test_guessing_a_password_still_locks_the_login(owner, settings):
    settings.LOGIN_MAX_FAILED_ATTEMPTS = 3
    for _ in range(3):
        APIClient().post(LOGIN, {"username": "owner", "password": "wrong"}, format="json")
    r = APIClient().post(LOGIN, {"username": "OWNER", "password": PASSWORD}, format="json")
    assert r.status_code == 429


def test_no_report_is_addressed_to_someone_without_an_email(owner):
    assert _daily_report_recipients() == []
