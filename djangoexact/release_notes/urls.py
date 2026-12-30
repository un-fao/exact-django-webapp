from rest_framework import routers

from . import views

router = routers.SimpleRouter()
router.register("", views.ReleaseNoteViewSet)

urlpatterns = router.urls
