from rest_framework.routers import DefaultRouter

from apps.crops.views import FieldViewSet, PlantingCycleViewSet

router = DefaultRouter()
router.register("crops/fields", FieldViewSet, basename="crop-field")
router.register("crops/cycles", PlantingCycleViewSet, basename="planting-cycle")

urlpatterns = router.urls
