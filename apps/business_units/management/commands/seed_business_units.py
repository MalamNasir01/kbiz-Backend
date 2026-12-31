from __future__ import annotations

from decimal import Decimal

from django.core.management.base import BaseCommand

from apps.business_units.models import BusinessUnit, SystemSetting, UnitOfMeasure

SEED_UNITS = [
    {
        "name": "Paint Shop",
        "slug": "paint-shop",
        "description": "Sealed architectural and industrial paints in 1L, 4L, and 20L containers.",
        "sells_online": True,
        "enable_poultry": False,
        "enable_crops": False,
        "receipt_prefix": "PNT",
        "sort_order": 1,
    },
    {
        "name": "Poultry",
        "slug": "poultry",
        "description": "Fresh farm eggs, live birds, and poultry products.",
        "sells_online": True,
        "enable_poultry": True,
        "enable_crops": False,
        "receipt_prefix": "PLT",
        "sort_order": 2,
    },
    {
        "name": "Crop Farm",
        "slug": "crop-farm",
        "description": "Seasonal farm harvests and agricultural produce.",
        "sells_online": True,
        "enable_poultry": False,
        "enable_crops": True,
        "receipt_prefix": "CRP",
        "sort_order": 3,
    },
]


class Command(BaseCommand):
    help = "Idempotently seed the 3 initial business units, default UOMs, and singleton SystemSetting."

    def handle(self, *args, **options):
        for unit_data in SEED_UNITS:
            unit, created = BusinessUnit.objects.get_or_create(
                slug=unit_data["slug"],
                defaults=unit_data,
            )
            verb = "Created" if created else "Exists"
            self.stdout.write(f"  {verb}: {unit.name} ({unit.receipt_prefix})")

        egg_uom, _ = UnitOfMeasure.objects.get_or_create(
            business_unit=None,
            code="egg",
            defaults={"name": "Egg", "allow_decimal": False, "conversion_factor": Decimal("1")},
        )
        global_uoms = [
            ("Litre", "L", True, None, Decimal("1")),
            ("Kilogram", "kg", True, None, Decimal("1")),
            ("Piece", "pcs", False, None, Decimal("1")),
            ("Container", "tin", False, None, Decimal("1")),
            ("Bag", "bag", True, None, Decimal("1")),
            ("Bird", "bird", False, None, Decimal("1")),
            ("Crate (30 eggs)", "crate", False, egg_uom, Decimal("30")),
        ]
        for name, code, allow_decimal, base_uom, factor in global_uoms:
            UnitOfMeasure.objects.get_or_create(
                business_unit=None,
                code=code,
                defaults={
                    "name": name,
                    "allow_decimal": allow_decimal,
                    "base_uom": base_uom,
                    "conversion_factor": factor,
                },
            )

        SystemSetting.get_solo()
        self.stdout.write(self.style.SUCCESS("Business units, UOMs, and system settings seeded."))
