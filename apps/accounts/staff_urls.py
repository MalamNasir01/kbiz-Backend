from rest_framework.routers import DefaultRouter

from apps.accounts.views import CustomerProfileViewSet, StaffUserViewSet

router = DefaultRouter()
router.register("users", StaffUserViewSet, basename="staff-user")
router.register("customers", CustomerProfileViewSet, basename="customer-profile")

urlpatterns = router.urls
