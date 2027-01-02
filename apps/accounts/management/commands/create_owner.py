from __future__ import annotations

import getpass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User, UserRole
from apps.audit.services import record_audit_event


class Command(BaseCommand):
    help = "One-time CLI command to create the initial Owner account (no default passwords shipped)."

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True, help="What the owner types to sign in")
        parser.add_argument("--full-name", required=True, help="Owner full name")
        parser.add_argument(
            "--password",
            default=None,
            help="Owner password (if omitted, prompted securely via TTY)",
        )

    def handle(self, *args, **options):
        username = options["username"].strip().lower()
        full_name = options["full_name"].strip()
        password = options["password"]

        if User.objects.filter(role=UserRole.OWNER).exists():
            raise CommandError(
                "An Owner account already exists. Use the admin interface or staff API to manage users."
            )
        if User.objects.filter(username=username).exists():
            raise CommandError(f"A user called {username} already exists.")

        if not password:
            password = getpass.getpass("Owner password: ")
            confirm = getpass.getpass("Confirm password: ")
            if password != confirm:
                raise CommandError("Passwords do not match.")

        try:
            validate_password(password)
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages)) from exc

        owner = User.objects.create_owner(username=username, password=password, full_name=full_name)
        record_audit_event(
            actor=owner,
            action="owner.bootstrapped",
            entity_type="User",
            entity_id=owner.id,
            after_data={"username": owner.username, "role": owner.role},
        )
        self.stdout.write(self.style.SUCCESS(f"Owner account created: {owner.username}"))
