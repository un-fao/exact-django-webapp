"""Drained, not drained / rewetted and peat extraction areas of an organic soil cannot exceed the activity area.

Run with:
    python manage.py test api.tests.test_organic_soil_area_check
"""

from rest_framework import status

import api.models as models
from api.tests.unit.utils import APITestCaseMixin


class OrganicSoilAreaCheckTestCase(APITestCaseMixin):
    def setUp(self):
        super().setUp()
        project = models.Project.objects.get(id=self.create_project().data["id"])
        module_types = [models.ModuleType.objects.get(class_name=name) for name in ("Grassland", "OrganicSoil")]
        response = self.create_activity(project, self.user, module_types)  # area 100 ha
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.module = models.OrganicSoil.objects.get(activity_id=response.data["id"])

    def test_areas_within_the_activity_are_accepted(self):
        response = self.edit_module(self.module, self.user, {"drainage_area_w": 60, "area_not_drained_w": 30, "peat_area_w": 10})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def test_areas_above_the_activity_are_rejected(self):
        response = self.edit_module(self.module, self.user, {"drainage_area_w": 60, "area_not_drained_w": 50})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("drainage_area_w", response.data)

        # The saved values count too: a later edit of one field alone is checked against them.
        self.assertEqual(self.edit_module(self.module, self.user, {"drainage_area_start": 80}).status_code, status.HTTP_200_OK)
        response = self.edit_module(self.module, self.user, {"peat_area_start": 30})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.module.refresh_from_db()
        self.assertIsNone(self.module.peat_area_start)
