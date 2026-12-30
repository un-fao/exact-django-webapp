"""The start biomass stock reaches the inventory whatever the land becomes, and never the emissions."""

from unittest import mock

from django.core.exceptions import ValidationError

import api.calculators as calculators
import api.models as models
from api.utilities import ScenarioTypes
from math_model.no_time_dependency_final.ghg_emissions_classes import ActivityTypes

from . import base_module
from .factories import ready_payload

CALCULATORS = {
    "AnnualCropland": calculators.AnnualCropCalculator,
    "FloodedRice": calculators.FloodedRiceCalculator,
    "Grassland": calculators.GrasslandCalculator,
    "SetAside": calculators.SetAsideCalculator,
    "OtherLand": calculators.OtherLandCalculator,
    "Settlement": calculators.SettlementCalculator,
}


class StartBiomassStockTestCase(base_module.BaseLandUseChangeTestCase):
    # The base class tests expect one scenario built in setUp; these build their own.
    test_land_use_change_calculation = None
    test_module_edit_invalidates_cache = None

    def make_modules_ready(self):
        for module in {self.module_start, self.module_w, self.module_wo}:
            name = type(module).__name__
            if name == "SetAside":
                payload = {f"is_set_aside_{s}": True for s in ("start", "w", "wo")}
            elif name == "Settlement":
                # The settlement table holds no biomass, so only a Tier 2 value gives a stock.
                payload = {f"settlement_type_{s}": models.SettlementType.objects.order_by("pk").first().pk for s in ("start", "w", "wo")} | {"biomass_t2_start": 5.0}
            else:
                payload = ready_payload(name, self.activity)
            response = self.edit_module(module, self.user, payload)
            self.assertEqual(response.status_code, 200, response.data)

    def setup_without_land_use_change(self, name):
        module_type = models.ModuleType.objects.get(class_name=name)
        response = self.create_activity(self.project, self.user, [module_type])
        self.assertEqual(response.status_code, 200, response.data)
        self.activity = models.Activity.objects.get(id=response.data["id"])
        self.module_start = self.module_w = self.module_wo = getattr(models, name).objects.get(activity=self.activity)

    def start_default(self, module):
        return module.biomass_t2_start if isinstance(module, models.Settlement) else module.get_biomass_ef(ScenarioTypes.START).value

    def biomass_stock(self, calculator):
        return sum(row.value for row in calculator.inventory.emissions_by_sector_by_gas if row.activity == ActivityTypes.BIOMASS)

    def check(self, w, wo):
        for start, calculator_class in CALCULATORS.items():
            with self.subTest(start=start, w=w or start, wo=wo or start):
                if w or wo:
                    self.setup_land_use_change(start, w or start, wo or start)
                else:
                    self.setup_without_land_use_change(start)
                self.make_modules_ready()
                module = self.module_start
                module.refresh_from_db()
                default = self.start_default(module)
                self.assertGreater(default, 0)

                calculator = calculator_class(module)
                calculator.calculate()

                self.assertGreater(calculator.area, 0)
                self.assertAlmostEqual(self.biomass_stock(calculator), default * calculator.area * 44 / 12, places=3)

    def test_land_that_stays_the_same(self):
        self.check(w=None, wo=None)

    def test_converted_in_with_only(self):
        self.check(w="ForestManagement", wo=None)

    def test_converted_in_without_only(self):
        self.check(w=None, wo="ForestManagement")

    def test_converted_in_both(self):
        self.check(w="ForestManagement", wo="ForestManagement")

    def test_missing_default_leaves_the_stock_out(self):
        self.setup_land_use_change("Grassland", "ForestManagement", "ForestManagement")
        self.make_modules_ready()
        module = self.module_start
        module.refresh_from_db()
        with mock.patch.object(type(module), "get_biomass_ef", side_effect=ValidationError("missing")):
            calculator = calculators.GrasslandCalculator(module)
            calculator.calculate()
        self.assertFalse([r for r in calculator.inventory.emissions_by_sector_by_gas if r.activity == ActivityTypes.BIOMASS])
