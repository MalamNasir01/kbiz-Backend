from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from apps.poultry.models import BirdEventType, FlockBatch, FlockBirdEvent, FlockDailyRecord


class FlockBatchNoCostSerializer(serializers.ModelSerializer):
    live_bird_count = serializers.SerializerMethodField()

    class Meta:
        model = FlockBatch
        fields = [
            "id",
            "business_unit",
            "batch_code",
            "bird_type",
            "source",
            "arrival_date",
            "starting_count",
            "live_bird_count",
            "house",
            "status",
            "bird_variant",
            "egg_variant",
            "notes",
            "created_at",
        ]
        read_only_fields = ["id", "batch_code", "live_bird_count", "created_at"]

    def get_live_bird_count(self, obj: FlockBatch) -> int:
        from apps.poultry.services import compute_flock_summary

        return int(compute_flock_summary(obj, include_financials=False)["live_bird_count"])


class FlockBatchAdminSerializer(FlockBatchNoCostSerializer):
    class Meta(FlockBatchNoCostSerializer.Meta):
        fields = [*FlockBatchNoCostSerializer.Meta.fields, "acquisition_cost_kobo"]


class FlockDailyRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = FlockDailyRecord
        fields = [
            "id",
            "batch",
            "record_date",
            "deaths_count",
            "death_cause",
            "feed_variant",
            "feed_qty_used",
            "egg_variant",
            "good_eggs_qty",
            "broken_eggs_qty",
            "medication_note",
            "created_at",
        ]
        read_only_fields = ["id", "batch", "created_at"]


class CreateFlockDailyRecordSerializer(serializers.Serializer):
    record_date = serializers.DateField()
    deaths_count = serializers.IntegerField(min_value=0, default=0)
    death_cause = serializers.CharField(required=False, allow_blank=True, default="")
    feed_variant = serializers.UUIDField(required=False, allow_null=True, default=None)
    feed_qty_used = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0"), default=Decimal("0")
    )
    egg_variant = serializers.UUIDField(required=False, allow_null=True, default=None)
    good_eggs_qty = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0"), default=Decimal("0")
    )
    broken_eggs_qty = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0"), default=Decimal("0")
    )
    medication_note = serializers.CharField(required=False, allow_blank=True, default="")
    medication_cost_kobo = serializers.IntegerField(min_value=0, default=0)


class FlockBirdEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = FlockBirdEvent
        fields = ["id", "batch", "event_type", "count", "revenue_kobo", "reason", "event_date", "created_at"]
        read_only_fields = ["id", "batch", "created_at"]


class CreateFlockBirdEventSerializer(serializers.Serializer):
    event_type = serializers.ChoiceField(choices=BirdEventType.choices)
    count = serializers.IntegerField(min_value=1)
    revenue_kobo = serializers.IntegerField(min_value=0, default=0)
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    event_date = serializers.DateField()


class FlockSummaryResponseSerializer(serializers.Serializer):
    batch_id = serializers.UUIDField()
    batch_code = serializers.CharField()
    starting_count = serializers.IntegerField()
    total_deaths = serializers.IntegerField()
    total_birds_sold = serializers.IntegerField()
    total_birds_removed = serializers.IntegerField()
    live_bird_count = serializers.IntegerField()
    mortality_rate_pct = serializers.FloatField()
    total_feed_used_qty = serializers.CharField()
    total_good_eggs = serializers.CharField()
    total_broken_eggs = serializers.CharField()
    total_cost_kobo = serializers.IntegerField(required=False)
    total_revenue_kobo = serializers.IntegerField(required=False)
    profit_kobo = serializers.IntegerField(required=False)
