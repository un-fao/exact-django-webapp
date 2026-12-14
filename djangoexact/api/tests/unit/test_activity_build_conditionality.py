"""The activity builder keeps the NDC conditionality, on create and on edit.

Run with:
    python manage.py test api.tests.unit.test_activity_build_conditionality
"""

from django.urls import reverse
from rest_framework import status
from rest_framework.test import force_authenticate

import api.models as models
from api.views import ActivityViewSet

from . import base_module


class ActivityBuildConditionalityTestCase(base_module.BaseModuleTestCase):
    def setUp(self):
        self.ModuleClass = models.Energy
        super().setUp()

    def _build(self, **data):
        payload = {"name": "NDC", "project": self.project.id, "area": 100, "cost": 0, "module_types": [self.module_type.id], **data}
        request = self.request_factory.post(reverse("activities-list"), payload, format="json")
        force_authenticate(request, user=self.user)
        response = ActivityViewSet.as_view({"post": "build"})(request)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        return models.Activity.objects.get(id=response.data["id"])

    def test_create_and_edit_keep_conditionality(self):
        activity = self._build(conditionality="conditional")
        self.assertEqual(activity.conditionality, models.Activity.Conditionality.CONDITIONAL)

        activity = self._build(activity_id=activity.id, conditionality="unconditional")
        self.assertEqual(activity.conditionality, models.Activity.Conditionality.UNCONDITIONAL)

        # An edit that does not send the field leaves it as it is.
        activity = self._build(activity_id=activity.id)
        self.assertEqual(activity.conditionality, models.Activity.Conditionality.UNCONDITIONAL)

    def test_unknown_conditionality_is_rejected(self):
        request = self.request_factory.post(
            reverse("activities-list"),
            {"name": "NDC", "project": self.project.id, "cost": 0, "module_types": [self.module_type.id], "conditionality": "maybe"},
            format="json",
        )
        force_authenticate(request, user=self.user)
        response = ActivityViewSet.as_view({"post": "build"})(request)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
