"""Editing a land use change drops the cached results of its land modules, which calculate with the LUC's area.

Run with:
    python manage.py test api.tests.unit.test_luc_area_edit_cache
"""

from rest_framework import status

import api.models as models

from . import base_module

STALE = {"stale": 1}


class LucAreaEditCacheTestCase(base_module.BaseLandUseChangeTestCase):
    def setUp(self):
        super().setUp()
        self.setup_land_use_change("AnnualCropland", "Grassland", "AnnualCropland")
        self.make_modules_ready()

    def test_area_edit_drops_land_module_caches(self):
        for model in (models.AnnualCropland, models.Grassland):
            model.objects.filter(activity=self.activity).update(cached_results_total=STALE)

        response = self.edit_module(self.land_use_change, self.user, {"area": 250})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

        for model in (models.AnnualCropland, models.Grassland):
            self.assertIsNone(model.objects.get(activity=self.activity).cached_results_total, model.__name__)
