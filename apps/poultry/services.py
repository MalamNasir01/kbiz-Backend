from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum

from apps.accounts.models import User
from apps.audit.services import record_audit_event
from apps.catalog.models import ProductVariant
from apps.core.utils import multiply_kobo, round_kobo
from apps.inventory.models import MovementType
from apps.inventory.services import record_stock_movement
from apps.poultry.models import BirdEventType, FlockBatch, FlockBirdEvent, FlockDailyRecord
from apps.sales.models import PaymentStatus, SaleLine


def _rolling_egg_unit_cost_kobo(
    batch: FlockBatch,
    record_date: date,
    current_feed_cost_kobo: int,
    current_med_cost_kobo: int,
    current_good_eggs: Decimal,
) -> int:
    """
    Rolling 7-day feed + medication cost per good egg/crate collected
    (prevents wild daily unit-cost spikes on days without feed issue).
    """
    window_start = record_date - timedelta(days=6)
    agg = FlockDailyRecord.objects.filter(
        batch=batch, record_date__gte=window_start, record_date__lte=record_date
    ).aggregate(
        feed_cost=Sum("feed_cost_kobo"),
        med_cost=Sum("medication_cost_kobo"),
        eggs=Sum("good_eggs_qty"),
    )
    total_cost = (agg["feed_cost"] or 0) + (agg["med_cost"] or 0) + current_feed_cost_kobo + current_med_cost_kobo
    total_eggs = (agg["eggs"] or Decimal("0")) + current_good_eggs
    if total_eggs <= Decimal("0") or total_cost <= 0:
        return 0
    return round_kobo(Decimal(total_cost) / total_eggs)


def record_flock_daily_log(
    *,
    batch: FlockBatch,
    record_date: date,
    deaths_count: int = 0,
    death_cause: str = "",
    feed_variant: ProductVariant | None = None,
    feed_qty_used: Decimal = Decimal("0"),
    egg_variant: ProductVariant | None = None,
    good_eggs_qty: Decimal = Decimal("0"),
    broken_eggs_qty: Decimal = Decimal("0"),
    medication_note: str = "",
    medication_cost_kobo: int = 0,
    actor: User,
) -> FlockDailyRecord:
    if not batch.business_unit.enable_poultry:
        raise ValidationError("Poultry module is not enabled for this business unit.")
    if feed_qty_used > 0 and feed_variant is None:
        raise ValidationError("feed_variant is required when feed_qty_used > 0.")
    if good_eggs_qty > 0 and egg_variant is None:
        egg_variant = batch.egg_variant
        if egg_variant is None:
            raise ValidationError("egg_variant is required when good_eggs_qty > 0.")

    summary = compute_flock_summary(batch, include_financials=True)
    if deaths_count > summary["live_bird_count"]:
        raise ValidationError(
            f"Deaths ({deaths_count}) exceed current live bird count ({summary['live_bird_count']})."
        )

    with transaction.atomic():
        feed_cost_kobo = 0
        feed_movement_id = None
        if feed_qty_used > Decimal("0") and feed_variant is not None:
            if feed_variant.business_unit_id != batch.business_unit_id:
                raise ValidationError("Feed variant must belong to the same business unit.")
            feed_mv = record_stock_movement(
                variant_id=feed_variant.id,
                movement_type=MovementType.INTERNAL_USE,
                qty_delta=-feed_qty_used,
                reason=f"Feed used by flock {batch.batch_code} on {record_date}",
                source_type="poultry_daily_record",
                source_id=batch.id,
                actor=actor,
            )
            feed_cost_kobo = multiply_kobo(feed_mv.unit_cost_kobo, feed_qty_used)
            feed_movement_id = feed_mv.id

        egg_unit_cost_kobo = 0
        egg_movement_id = None
        if good_eggs_qty > Decimal("0") and egg_variant is not None:
            if egg_variant.business_unit_id != batch.business_unit_id:
                raise ValidationError("Egg variant must belong to the same business unit.")
            egg_unit_cost_kobo = _rolling_egg_unit_cost_kobo(
                batch, record_date, feed_cost_kobo, medication_cost_kobo, good_eggs_qty
            )
            egg_mv = record_stock_movement(
                variant_id=egg_variant.id,
                movement_type=MovementType.PRODUCTION,
                qty_delta=good_eggs_qty,
                unit_cost_kobo=egg_unit_cost_kobo,
                reason=f"Eggs collected from flock {batch.batch_code} on {record_date}",
                source_type="poultry_daily_record",
                source_id=batch.id,
                actor=actor,
                update_wac=True,
            )
            egg_movement_id = egg_mv.id

        record = FlockDailyRecord.objects.create(
            batch=batch,
            record_date=record_date,
            deaths_count=deaths_count,
            death_cause=death_cause.strip(),
            feed_variant=feed_variant,
            feed_qty_used=feed_qty_used,
            feed_cost_kobo=feed_cost_kobo,
            feed_movement_id=feed_movement_id,
            egg_variant=egg_variant,
            good_eggs_qty=good_eggs_qty,
            broken_eggs_qty=broken_eggs_qty,
            egg_unit_cost_kobo=egg_unit_cost_kobo,
            egg_movement_id=egg_movement_id,
            medication_note=medication_note.strip(),
            medication_cost_kobo=medication_cost_kobo,
            created_by=actor,
        )
        record_audit_event(
            actor=actor,
            action="poultry.daily_record_created",
            entity_type="FlockDailyRecord",
            entity_id=record.id,
            business_unit_id=batch.business_unit_id,
            after_data={
                "batch_code": batch.batch_code,
                "deaths_count": deaths_count,
                "feed_qty_used": str(feed_qty_used),
                "good_eggs_qty": str(good_eggs_qty),
            },
        )
        return record


def record_flock_bird_event(
    *,
    batch: FlockBatch,
    event_type: str,
    count: int,
    revenue_kobo: int,
    reason: str,
    event_date: date,
    actor: User,
) -> FlockBirdEvent:
    summary = compute_flock_summary(batch, include_financials=True)
    if count > summary["live_bird_count"]:
        raise ValidationError(
            f"Count ({count}) exceeds current live bird count ({summary['live_bird_count']})."
        )
    with transaction.atomic():
        event = FlockBirdEvent.objects.create(
            batch=batch,
            event_type=event_type,
            count=count,
            revenue_kobo=revenue_kobo,
            reason=reason.strip(),
            event_date=event_date,
            recorded_by=actor,
        )
        return event


def compute_flock_summary(batch: FlockBatch, *, include_financials: bool) -> dict[str, Any]:
    daily_agg = batch.daily_records.aggregate(
        deaths=Sum("deaths_count"),
        feed_qty=Sum("feed_qty_used"),
        feed_cost=Sum("feed_cost_kobo"),
        med_cost=Sum("medication_cost_kobo"),
        good_eggs=Sum("good_eggs_qty"),
        broken_eggs=Sum("broken_eggs_qty"),
    )
    sales_count = (
        batch.bird_events.filter(event_type=BirdEventType.SALE).aggregate(c=Sum("count"))["c"] or 0
    )
    removals_count = (
        batch.bird_events.filter(event_type=BirdEventType.REMOVAL).aggregate(c=Sum("count"))["c"]
        or 0
    )
    deaths = daily_agg["deaths"] or 0
    live_birds = max(0, batch.starting_count - deaths - sales_count - removals_count)
    mortality_rate = (
        round((deaths / batch.starting_count) * 100, 2) if batch.starting_count > 0 else 0.0
    )

    result: dict[str, Any] = {
        "batch_id": str(batch.id),
        "batch_code": batch.batch_code,
        "starting_count": batch.starting_count,
        "total_deaths": deaths,
        "total_birds_sold": sales_count,
        "total_birds_removed": removals_count,
        "live_bird_count": live_birds,
        "mortality_rate_pct": mortality_rate,
        "total_feed_used_qty": str(daily_agg["feed_qty"] or Decimal("0.000")),
        "total_good_eggs": str(daily_agg["good_eggs"] or Decimal("0.000")),
        "total_broken_eggs": str(daily_agg["broken_eggs"] or Decimal("0.000")),
    }

    if include_financials:
        total_cost = (
            batch.acquisition_cost_kobo
            + (daily_agg["feed_cost"] or 0)
            + (daily_agg["med_cost"] or 0)
        )
        direct_bird_rev = (
            batch.bird_events.filter(event_type=BirdEventType.SALE).aggregate(
                r=Sum("revenue_kobo")
            )["r"]
            or 0
        )
        linked_variant_ids = [vid for vid in (batch.egg_variant_id, batch.bird_variant_id) if vid]
        sales_rev = 0
        if linked_variant_ids:
            sales_rev = (
                SaleLine.objects.filter(
                    variant_id__in=linked_variant_ids,
                    sale__payment_status__in=[
                        PaymentStatus.PAID,
                        PaymentStatus.PARTIALLY_REFUNDED,
                    ],
                ).aggregate(r=Sum("line_total_kobo"))["r"]
                or 0
            )
        total_rev = direct_bird_rev + sales_rev
        result["total_cost_kobo"] = total_cost
        result["total_revenue_kobo"] = total_rev
        result["profit_kobo"] = total_rev - total_cost

    return result
