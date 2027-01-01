from django.urls import path

from apps.inventory.views import (
    LowStockAlertAckView,
    LowStockAlertListView,
    ManualStockAdjustmentView,
    OfflineStockConflictListView,
    OfflineStockConflictResolveView,
    RestockView,
    StockBalanceListView,
    StockMovementListView,
    StockReconciliationView,
)

urlpatterns = [
    path("inventory/balances/", StockBalanceListView.as_view(), name="inventory-balances"),
    path("inventory/movements/", StockMovementListView.as_view(), name="inventory-movements"),
    path("inventory/adjustments/", ManualStockAdjustmentView.as_view(), name="inventory-adjustments"),
    path("inventory/restock/", RestockView.as_view(), name="inventory-restock"),
    path("inventory/reconcile/", StockReconciliationView.as_view(), name="inventory-reconcile"),
    path("inventory/low-stock-alerts/", LowStockAlertListView.as_view(), name="inventory-low-stock-alerts"),
    path("inventory/low-stock-alerts/<uuid:pk>/ack/", LowStockAlertAckView.as_view(), name="inventory-low-stock-ack"),
    path("inventory/offline-conflicts/", OfflineStockConflictListView.as_view(), name="inventory-offline-conflicts"),
    path(
        "inventory/offline-conflicts/<uuid:pk>/resolve/",
        OfflineStockConflictResolveView.as_view(),
        name="inventory-offline-conflict-resolve",
    ),
]
