"""Organic soil fire burns the drained area for a drained-peat wildfire, the rest for an undrained-peat one.

Run with:
    python manage.py test api.tests.test_organic_soil_fire_area
"""

import dataclasses
import unittest

from rest_framework import status

import api.calculators as calcs
import api.models as models
from api.tests.unit.utils import APITestCaseMixin
from math_model.no_time_dependency_final.ghg_emissions_classes import ActivityTypes, GasTypes
from math_model.no_time_dependency_final.inlands import AnnexedModule

AREA = 100.0


class OrganicSoilFireAreaTestCase(APITestCaseMixin):
    def setUp(self):
        super().setUp()
        project = models.Project.objects.get(id=self.create_project().data["id"])
        module_types = [models.ModuleType.objects.get(class_name=name) for name in ("Grassland", "OrganicSoil")]
        response = self.create_activity(project, self.user, module_types)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.module = models.OrganicSoil.objects.get(activity_id=response.data["id"])

    def test_fire_area_follows_the_fire_type(self):
        calculator = calcs.OrganicSoilCalculator(self.module)
        calculator.area_affected_by_module = AREA
        fire = {f.name_en: f for f in models.FireType.objects.all()}

        self.assertEqual(calculator.fire_area(fire["Wildfire Drained Peat"], 30.0), 30.0)
        self.assertEqual(calculator.fire_area(fire["Wildfire Undrained Peat"], 30.0), 70.0)
        self.assertEqual(calculator.fire_area(fire["Prescribed Fire (E.G. Land Mgnt)"], 30.0), AREA)
        self.assertEqual(calculator.fire_area(fire["Wildfire Drained Peat"], None), 0.0)
        # A drained area above the activity area cannot burn more than the activity.
        self.assertEqual(calculator.fire_area(fire["Wildfire Drained Peat"], 150.0), AREA)


def _fire_co2(fire_area_end):
    kwargs = {f.name: (None if "tier_2" in f.name else 0.0) for f in dataclasses.fields(AnnexedModule)}
    kwargs.update(
        implementation_time=5, capitalization_time=5, rate_type="linear", delay=0,
        fire_boolean_end=True, fire_periodicity_end=1, area_affected_by_action_end=AREA, fire_area_end=fire_area_end,
        dry_matter_ref_fire=10.0, percentage_area_burned_end=1.0, ef_co2_ref_fire=100.0, ef_co_ref_fire=0.0, ef_ch4_ref_fire=0.0,
        methane_constant=27.0, nitrous_constant=273.0, maximum_area_for_water_management=AREA,
    )
    module = AnnexedModule(**kwargs)
    module.calculate_emissions()
    return sum(e.value for s in module.result.yearly_emissions_by_sector_by_gas if s.activity == ActivityTypes.FIRE_ON_SOIL and s.gas_type == GasTypes.CO2 for e in s.emissions)


class FireAreaMathTests(unittest.TestCase):
    def test_fire_emissions_scale_with_the_burned_area(self):
        whole = _fire_co2(None)
        self.assertGreater(whole, 0)
        self.assertAlmostEqual(_fire_co2(30.0), whole * 0.3)
        self.assertEqual(_fire_co2(0.0), 0)
