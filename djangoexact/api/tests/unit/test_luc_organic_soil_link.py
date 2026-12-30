import logging

from django.urls import reverse
from rest_framework import status
from rest_framework.test import force_authenticate

import api.models as models
from api.views import ActivityViewSet
from api.tests.unit.utils import APITestCaseMixin

logging.getLogger().setLevel(logging.CRITICAL)
logging.getLogger("django").setLevel(logging.CRITICAL)


class LucOrganicSoilLinkTestCase(APITestCaseMixin):
    """
    A LUC's Organic Soil must keep OrganicSoil.land_use_change set after the activity is rebuilt.

    When the link was left empty, OrganicSoilCalculator fell back to the parent module lookup, got the
    "Land Use Change" module type and failed with "Could not find EF On-Site Drainage Start for Land Use Change".
    """

    def setUp(self):
        super().setUp()
        self.project = models.Project.objects.get(id=self.create_project().data["id"])
        self.annual = models.ModuleType.objects.get(class_name="AnnualCropland")
        self.forest = models.ModuleType.objects.get(class_name="ForestManagement")
        self.organic_soil_type = models.ModuleType.objects.get(class_name="OrganicSoil")

    def build(self, land_use_change, activity_id=None, module_types=(), module_type_w=None):
        data = {
            "name": "Organic soil link",
            "project": self.project.id,
            "area": 100,
            "cost": 0,
            "module_types": [mt.id for mt in (*module_types, self.organic_soil_type)],
        }
        if activity_id:
            data["activity_id"] = activity_id
        if land_use_change:
            data["land_use_change"] = {
                "module_type_start": self.annual.id,
                "module_type_w": (module_type_w or self.forest).id,
                "module_type_wo": self.annual.id,
            }
        view = ActivityViewSet.as_view({"post": "build"})
        request = self.request_factory.post(reverse("activities-list"), data, format="json")
        force_authenticate(request, user=self.user)
        response = view(request)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        return models.Activity.objects.get(id=response.data["id"])

    def assert_linked(self, activity):
        luc = models.LandUseChange.objects.get(activity=activity)
        soil = models.OrganicSoil.objects.get(activity=activity)
        self.assertEqual(luc.organic_soil_id, soil.id)
        self.assertEqual(soil.land_use_change_id, luc.id)

    def test_land_module_with_organic_soil_turned_into_luc(self):
        activity = self.build(land_use_change=False, module_types=[self.annual])
        self.build(land_use_change=True, activity_id=activity.id)
        self.assert_linked(activity)

    def test_changing_land_use_drops_cached_results_of_kept_modules(self):
        # Organic soil takes its EFs from the LUC module types but is only re-saved when the area changes,
        # so a duplicated activity kept serving the results of its original land use.
        activity = self.build(land_use_change=True)
        models.OrganicSoil.objects.filter(activity=activity).update(cached_results_total={"stale": 1}, last_cached_at="2026-01-01T00:00Z")

        grassland = models.ModuleType.objects.get(class_name="Grassland")
        self.build(land_use_change=True, activity_id=activity.id, module_type_w=grassland)
        soil = models.OrganicSoil.objects.get(activity=activity)
        self.assertIsNone(soil.cached_results_total)
        self.assertIsNone(soil.last_cached_at)

    def test_rebuild_relinks_broken_link(self):
        activity = self.build(land_use_change=True)
        models.OrganicSoil.objects.filter(activity=activity).update(land_use_change=None)

        self.build(land_use_change=True, activity_id=activity.id)
        self.assert_linked(activity)
