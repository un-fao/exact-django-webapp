"""The activity builder keeps the SOCref Tier 2 entered when the activity is created.

Run with:
    python manage.py test api.tests.unit.test_activity_build_soc
"""

from django.urls import reverse
from rest_framework import status
from rest_framework.test import force_authenticate

import api.models as models
from api.views import ActivityViewSet

from . import base_module


class ActivityBuildSocTestCase(base_module.BaseModuleTestCase):
    def setUp(self):
        self.ModuleClass = models.Energy
        super().setUp()

    def _build(self, **data):
        payload = {"name": "SOC", "project": self.project.id, "area": 100, "cost": 0, "module_types": [self.module_type.id], **data}
        request = self.request_factory.post(reverse("activities-list"), payload, format="json")
        force_authenticate(request, user=self.user)
        response = ActivityViewSet.as_view({"post": "build"})(request)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        return models.Activity.objects.get(id=response.data["id"])

    def test_create_saves_soc_t2(self):
        self.assertEqual(self._build(soc_t2=42.5).soc_t2, 42.5)

    def test_create_without_soc_t2_leaves_it_empty(self):
        self.assertIsNone(self._build().soc_t2)
        self.assertIsNone(self._build(soc_t2=None).soc_t2)
