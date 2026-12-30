"""Rewetting uses the entered "Area not drained or rewetted", not only the drop in drained area.

Run with:
    python manage.py test api.tests.test_organic_soil_rewetted_area
"""

import dataclasses
import unittest

from math_model.no_time_dependency_final.ghg_emissions_classes import ActivityTypes, GasTypes
from math_model.no_time_dependency_final.inlands import AnnexedModule

AREA = 100.0
EF_CO2 = 2.0


def _rewetting_co2(area_drained_start, area_drained_end, area_not_drained_start=None, area_not_drained_end=None):
    kwargs = {f.name: (None if "tier_2" in f.name else 0.0) for f in dataclasses.fields(AnnexedModule)}
    kwargs.update(
        implementation_time=1, capitalization_time=0, rate_type="immediate", delay=0,
        fire_boolean_end=False, fire_periodicity_end=1, fire_area_end=None,
        area_drained_start=area_drained_start, area_drained_end=area_drained_end,
        area_not_drained_start=area_not_drained_start, area_not_drained_end=area_not_drained_end,
        ef_co2_rewetting_final=EF_CO2, methane_constant=27.0, nitrous_constant=273.0,
        area_affected_by_action_end=AREA, maximum_area_for_water_management=AREA,
    )
    kwargs = {k: v for k, v in kwargs.items() if k in {f.name for f in dataclasses.fields(AnnexedModule)}}
    module = AnnexedModule(**kwargs)
    module.calculate_emissions()
    return sum(e.value for s in module.result.yearly_emissions_by_sector_by_gas if s.activity == ActivityTypes.REWETTING and s.gas_type == GasTypes.CO2 for e in s.emissions)


def _per_ha():
    return EF_CO2 * 44 / 12


class RewettedAreaTests(unittest.TestCase):
    def test_without_an_entered_area_the_drop_in_drainage_is_rewetted(self):
        self.assertAlmostEqual(_rewetting_co2(100.0, 40.0), 60 * _per_ha())

    def test_entered_area_is_used(self):
        # 60 ha stop being drained, but only 30 ha are reported as rewetted.
        self.assertAlmostEqual(_rewetting_co2(100.0, 40.0, area_not_drained_start=0.0, area_not_drained_end=30.0), 30 * _per_ha())

    def test_rewetted_area_cannot_exceed_the_drained_start(self):
        self.assertAlmostEqual(_rewetting_co2(20.0, 0.0, area_not_drained_start=0.0, area_not_drained_end=90.0), 20 * _per_ha())

    def test_nothing_drained_nothing_rewetted(self):
        self.assertEqual(_rewetting_co2(0.0, 0.0, area_not_drained_start=0.0, area_not_drained_end=50.0), 0)
