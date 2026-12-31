from rest_framework.routers import DefaultRouter

from apps.poultry.views import FlockBatchViewSet

router = DefaultRouter()
router.register("poultry/batches", FlockBatchViewSet, basename="flock-batch")

urlpatterns = router.urls
