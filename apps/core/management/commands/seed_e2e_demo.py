from __future__ import annotations

import os
from decimal import Decimal

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.business_units.models import BusinessUnit, SystemSetting, UnitOfMeasure
from apps.catalog.models import Category, Product, ProductVariant
from apps.inventory.models import MovementType, StockBalance
from apps.inventory.services import record_stock_movement
from apps.sales.models import DeliveryZone


class Command(BaseCommand):
    help = "Seed local/E2E demo catalog and users using credentials from environment variables."

    def handle(self, *args, **options) -> None:
        if not settings.DEBUG and os.environ.get("ALLOW_E2E_SEED") != "true":
            raise CommandError("Refusing to run E2E seed outside DEBUG/E2E mode.")

        owner_email = os.environ.get("E2E_OWNER_EMAIL", "").strip().lower()
        owner_password = os.environ.get("E2E_OWNER_PASSWORD", "")
        cashier_email = os.environ.get("E2E_CASHIER_EMAIL", "").strip().lower()
        cashier_password = os.environ.get("E2E_CASHIER_PASSWORD", "")
        if not all([owner_email, owner_password, cashier_email, cashier_password]):
            raise CommandError(
                "E2E_OWNER_EMAIL, E2E_OWNER_PASSWORD, E2E_CASHIER_EMAIL, and "
                "E2E_CASHIER_PASSWORD environment variables are required."
            )

        call_command("seed_business_units")

        owner, created = User.objects.get_or_create(
            email=owner_email,
            defaults={
                "full_name": "Kwargana Owner",
                "role": UserRole.OWNER,
                "is_staff": True,
                "is_active": True,
            },
        )
        owner.set_password(owner_password)
        owner.role = UserRole.OWNER
        owner.is_2fa_enabled = False
        owner.save()

        cashier, _ = User.objects.get_or_create(
            email=cashier_email,
            defaults={
                "full_name": "Shop Cashier",
                "role": UserRole.CASHIER,
                "is_active": True,
            },
        )
        cashier.set_password(cashier_password)
        cashier.role = UserRole.CASHIER
        cashier.save()

        paint = BusinessUnit.objects.get(slug="paint-shop")
        poultry = BusinessUnit.objects.get(slug="poultry")
        UserBusinessUnitMembership.objects.update_or_create(
            user=cashier, business_unit=paint, defaults={"max_discount_bps": 500}
        )

        setting = SystemSetting.get_solo()
        setting.whatsapp_number_e164 = "+2348030001111"
        setting.contact_phone = "+2348030001111"
        setting.save()

        DeliveryZone.objects.update_or_create(
            state="Kaduna",
            area_name="Barnawa",
            defaults={"fee_kobo": 250_000, "estimated_delivery": "Same day", "is_active": True},
        )

        uom_tin = UnitOfMeasure.objects.get(code="tin")
        uom_crate = UnitOfMeasure.objects.get(code="crate")

        cat_paint, _ = Category.objects.get_or_create(business_unit=paint, name="Emulsion Paint")
        cat_poultry, _ = Category.objects.get_or_create(business_unit=poultry, name="Table Eggs")

        prod_paint, _ = Product.objects.get_or_create(
            slug="royal-silk-emulsion",
            defaults={
                "business_unit": paint,
                "category": cat_paint,
                "name": "Royal Silk Emulsion",
                "colour": "Brilliant White",
                "description": "Washable interior/exterior silk emulsion paint in sealed containers.",
                "is_published_online": True,
                "is_active": True,
            },
        )
        var_paint, _ = ProductVariant.objects.get_or_create(
            sku="PNT-SILK-20L",
            defaults={
                "product": prod_paint,
                "business_unit": paint,
                "size_label": "20L",
                "uom": uom_tin,
                "buying_cost_kobo": 1_800_000,
                "retail_price_kobo": 2_500_000,
                "wholesale_price_kobo": 2_200_000,
                "min_wholesale_qty": Decimal("5.000"),
                "low_stock_threshold": Decimal("3.000"),
            },
        )
        bal_paint, _ = StockBalance.objects.get_or_create(variant=var_paint, business_unit=paint)
        if bal_paint.on_hand_qty < Decimal("10.000"):
            record_stock_movement(
                variant_id=var_paint.id,
                movement_type=MovementType.PURCHASE,
                qty_delta=Decimal("20.000"),
                unit_cost_kobo=1_800_000,
                reason="E2E opening stock",
                actor=owner,
            )

        prod_egg, _ = Product.objects.get_or_create(
            slug="farm-fresh-eggs",
            defaults={
                "business_unit": poultry,
                "category": cat_poultry,
                "name": "Farm Fresh Eggs",
                "description": "Freshly laid brown table eggs packed 30 per crate.",
                "is_published_online": True,
                "is_active": True,
            },
        )
        var_egg, _ = ProductVariant.objects.get_or_create(
            sku="PLT-EGG-CRT",
            defaults={
                "product": prod_egg,
                "business_unit": poultry,
                "size_label": "1 Crate (30 eggs)",
                "uom": uom_crate,
                "buying_cost_kobo": 350_000,
                "retail_price_kobo": 480_000,
                "wholesale_price_kobo": 450_000,
                "min_wholesale_qty": Decimal("10.000"),
                "low_stock_threshold": Decimal("5.000"),
            },
        )
        bal_egg, _ = StockBalance.objects.get_or_create(variant=var_egg, business_unit=poultry)
        if bal_egg.on_hand_qty < Decimal("10.000"):
            record_stock_movement(
                variant_id=var_egg.id,
                movement_type=MovementType.PRODUCTION,
                qty_delta=Decimal("15.000"),
                unit_cost_kobo=350_000,
                reason="E2E opening eggs",
                actor=owner,
            )

        self.stdout.write(self.style.SUCCESS("Seeded E2E demo data successfully."))
