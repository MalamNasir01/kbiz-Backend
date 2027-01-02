from __future__ import annotations

from rest_framework import serializers

from apps.reports.models import DailyReport


class BestSellerSerializer(serializers.Serializer):
    sku = serializers.CharField()
    product_name = serializers.CharField()
    qty_sold = serializers.CharField()
    revenue_kobo = serializers.IntegerField()


class UnitBreakdownSerializer(serializers.Serializer):
    business_unit_id = serializers.UUIDField()
    business_unit_name = serializers.CharField()
    orders_count = serializers.IntegerField()
    revenue_kobo = serializers.IntegerField()
    refunds_kobo = serializers.IntegerField()
    cogs_kobo = serializers.IntegerField()
    gross_profit_kobo = serializers.IntegerField()
    expenses_kobo = serializers.IntegerField()
    inventory_losses_kobo = serializers.IntegerField()
    net_profit_kobo = serializers.IntegerField()


class PeriodMetricsSerializer(serializers.Serializer):
    window_start = serializers.CharField()
    window_end = serializers.CharField()
    revenue_kobo = serializers.IntegerField()
    refunds_kobo = serializers.IntegerField()
    tax_collected_kobo = serializers.IntegerField()
    cogs_kobo = serializers.IntegerField()
    gross_profit_kobo = serializers.IntegerField()
    expenses_kobo = serializers.IntegerField()
    inventory_losses_kobo = serializers.IntegerField()
    net_profit_kobo = serializers.IntegerField()
    orders_count = serializers.IntegerField()
    average_sale_kobo = serializers.IntegerField()
    low_stock_count = serializers.IntegerField()
    stock_value_kobo = serializers.IntegerField()
    unpaid_orders_count = serializers.IntegerField()
    unpaid_orders_total_kobo = serializers.IntegerField()
    payment_methods = serializers.DictField(child=serializers.IntegerField())
    best_sellers = BestSellerSerializer(many=True)
    by_business_unit = UnitBreakdownSerializer(many=True)


class AnalysisPointSerializer(serializers.Serializer):
    start = serializers.DateTimeField()
    orders_count = serializers.IntegerField()
    sales_kobo = serializers.IntegerField()
    expenses_kobo = serializers.IntegerField(allow_null=True)
    profit_kobo = serializers.IntegerField(allow_null=True)


class NamedAmountSerializer(serializers.Serializer):
    name = serializers.CharField()
    amount_kobo = serializers.IntegerField()


class AnalysisResponseSerializer(serializers.Serializer):
    step = serializers.ChoiceField(choices=["hour", "day", "month"])
    points = AnalysisPointSerializer(many=True)
    sales_by_category = NamedAmountSerializer(many=True)
    expenses_by_category = NamedAmountSerializer(many=True)
    summary = PeriodMetricsSerializer()


class DashboardResponseSerializer(serializers.Serializer):
    range = serializers.CharField()
    current = PeriodMetricsSerializer()
    previous = PeriodMetricsSerializer()


class ReportJsonResponseSerializer(serializers.Serializer):
    report_type = serializers.CharField()
    headers = serializers.ListField(child=serializers.CharField())
    rows = serializers.ListField(child=serializers.ListField())
    summary = PeriodMetricsSerializer()


class DailyReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = DailyReport
        fields = [
            "id",
            "report_date",
            "window_start",
            "window_end",
            "version",
            "status",
            "summary_json",
            "recipients_json",
            "sent_at",
            "last_error",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields
