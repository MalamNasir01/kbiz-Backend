import os

from .base import *  # noqa: F403

DEBUG = False
SECRET_KEY = "test-secret-key-for-automated-tests-only"  # noqa: S105
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "testserver"]

# Fast password hashing in tests while keeping Argon2 in base/production
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
CORS_ALLOWED_ORIGINS = [
    "http://localhost:5173",
    "http://localhost:5174",
]
CSRF_TRUSTED_ORIGINS = [
    "http://localhost:5173",
    "http://localhost:5174",
]

# Allow Postgres override in CI/local Docker; default to local Postgres kbiz_test
DATABASES["default"]["NAME"] = os.environ.get("POSTGRES_DB", "kbiz")  # noqa: F405
