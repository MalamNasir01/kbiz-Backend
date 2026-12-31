from rest_framework.routers import DefaultRouter

from apps.finance.views import ExpenseCategoryViewSet, ExpenseViewSet

router = DefaultRouter()
router.register("expense-categories", ExpenseCategoryViewSet, basename="expense-category")
router.register("expenses", ExpenseViewSet, basename="expense")

urlpatterns = router.urls
