from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum

from apps.accounts.models import User
from apps.audit.services import record_audit_event
from apps.catalog.models import ProductVariant
from apps.core.utils import multiply_kobo, round_kobo
from apps.crops.models import (
    CropHarvestRecord,
    CropInputUsage,
    CycleStatus,
    PlantingCycle,
)
from apps.inventory.models import MovementType
from apps.inventory.services import record_stock_movement
from apps.sales.models import PaymentStatus, SaleLine


def record_crop_input_usage(
    *,
    cycle: PlantingCycle,
    variant: ProductVariant,
    qty_used: Decimal,
    usage_date: date,
    notes: str,
    actor: User,
) -> CropInputUsage:
    if variant.business_unit_id != cycle.business_unit_id:
        raise ValidationError("Input variant must belong to the same business unit as the cycle.")
    with transaction.atomic():
        mv = record_stock_movement(
            variant_id=variant.id,
            movement_type=MovementType.INTERNAL_USE,
            qty_delta=-qty_used,
            reason=f"Crop input for {cycle.cycle_code} ({cycle.crop_name})",
            source_type="crop_input_usage",
            source_id=cycle.id,
            actor=actor,
        )
        total_cost = multiply_kobo(mv.unit_cost_kobo, qty_used)
        usage = CropInputUsage.objects.create(
            cycle=cycle,
            variant=variant,
            qty_used=qty_used,
            unit_cost_kobo=mv.unit_cost_kobo,
            total_cost_kobo=total_cost,
            usage_date=usage_date,
            stock_movement_id=mv.id,
            notes=notes.strip(),
            recorded_by=actor,
        )
        return usage


def record_crop_harvest(
    *,
    cycle: PlantingCycle,
    harvest_variant: ProductVariant,
    harvested_qty: Decimal,
    loss_qty: Decimal,
    harvest_date: date,
    notes: str,
    actor: User,
) -> CropHarvestRecord:
    if harvest_variant.business_unit_id != cycle.business_unit_id:
        raise ValidationError("Harvest variant must belong to the same business unit as the cycle.")
    with transaction.atomic():
        locked_cycle = PlantingCycle.objects.select_for_update().get(id=cycle.id)
        input_cost = locked_cycle.input_usages.aggregate(c=Sum("total_cost_kobo"))["c"] or 0
        direct_cost = locked_cycle.direct_costs.aggregate(c=Sum("amount_kobo"))["c"] or 0
        unallocated_wip = max(0, (input_cost + direct_cost) - locked_cycle.allocated_wip_kobo)

        unit_cost_kobo = (
            round_kobo(Decimal(unallocated_wip) / harvested_qty)
            if unallocated_wip > 0 and harvested_qty > 0
            else 0
        )

        mv = record_stock_movement(
            variant_id=harvest_variant.id,
            movement_type=MovementType.PRODUCTION,
            qty_delta=harvested_qty,
            unit_cost_kobo=unit_cost_kobo,
            reason=f"Harvest from {locked_cycle.cycle_code} ({locked_cycle.crop_name})",
            source_type="crop_harvest",
            source_id=locked_cycle.id,
            actor=actor,
            update_wac=True,
        )

        rec = CropHarvestRecord.objects.create(
            cycle=locked_cycle,
            harvest_variant=harvest_variant,
            harvested_qty=harvested_qty,
            loss_qty=loss_qty,
            unit_cost_kobo=unit_cost_kobo,
            harvest_date=harvest_date,
            stock_movement_id=mv.id,
            notes=notes.strip(),
            recorded_by=actor,
        )

        locked_cycle.allocated_wip_kobo = input_cost + direct_cost
        locked_cycle.actual_harvest_date = harvest_date
        if locked_cycle.status in {CycleStatus.PLANNED, CycleStatus.GROWING}:
            locked_cycle.status = CycleStatus.HARVESTING
        locked_cycle.save(
            update_fields=["allocated_wip_kobo", "actual_harvest_date", "status", "updated_at"]
        )
        record_audit_event(
            actor=actor,
            action="crops.harvest_recorded",
            entity_type="CropHarvestRecord",
            entity_id=rec.id,
            business_unit_id=locked_cycle.business_unit_id,
            after_data={
                "cycle_code": locked_cycle.cycle_code,
                "harvested_qty": str(harvested_qty),
                "unit_cost_kobo": unit_cost_kobo,
            },
        )
        return rec


def compute_cycle_summary(cycle: PlantingCycle, *, include_financials: bool) -> dict[str, Any]:
    harvest_agg = cycle.harvests.aggregate(
        harvested=Sum("harvested_qty"),
        losses=Sum("loss_qty"),
    )
    total_harvested = harvest_agg["harvested"] or Decimal("0.000")
    total_losses = harvest_agg["losses"] or Decimal("0.000")
    yield_per_area = (
        float((total_harvested / cycle.area_planted).quantize(Decimal("0.01")))
        if cycle.area_planted > Decimal("0")
        else 0.0
    )

    result: dict[str, Any] = {
        "cycle_id": str(cycle.id),
        "cycle_code": cycle.cycle_code,
        "crop_name": cycle.crop_name,
        "status": cycle.status,
        "area_planted": str(cycle.area_planted),
        "total_harvested_qty": str(total_harvested),
        "total_loss_qty": str(total_losses),
        "yield_per_area": yield_per_area,
    }

    if include_financials:
        input_cost = cycle.input_usages.aggregate(c=Sum("total_cost_kobo"))["c"] or 0
        direct_cost = cycle.direct_costs.aggregate(c=Sum("amount_kobo"))["c"] or 0
        total_cost = input_cost + direct_cost
        harvest_variant_ids = list(
            cycle.harvests.values_list("harvest_variant_id", flat=True).distinct()
        )
        revenue = 0
        if harvest_variant_ids:
            revenue = (
                SaleLine.objects.filter(
                    variant_id__in=harvest_variant_ids,
                    sale__payment_status__in=[
                        PaymentStatus.PAID,
                        PaymentStatus.PARTIALLY_REFUNDED,
                    ],
                ).aggregate(r=Sum("line_total_kobo"))["r"]
                or 0
            )
        result["total_input_cost_kobo"] = input_cost
        result["total_direct_cost_kobo"] = direct_cost
        result["total_cost_kobo"] = total_cost
        result["total_revenue_kobo"] = revenue
        result["profit_kobo"] = revenue - total_cost

    return result
