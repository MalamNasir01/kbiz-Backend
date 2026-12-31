from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.sales.services import expire_unconfirmed_orders


class Command(BaseCommand):
    help = "Cancel expired unconfirmed website orders and release their reserved stock exact-once."

    def handle(self, *args, **options):
        count = expire_unconfirmed_orders()
        self.stdout.write(self.style.SUCCESS(f"Expired {count} unconfirmed order(s)."))
