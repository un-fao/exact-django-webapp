"""Results served from caches written before inventory rows had "kind" still carry it.

Live caches and frozen snapshots store inventory rows without "kind". The results endpoint fills
it at read time, so a response never mixes rows with and without it. A live cache whose module's
inventory rows changed since it was written is recalculated instead: by the results endpoint, by
the report and before freezing. No database: modules are mocks.
"""

import os
import unittest
from datetime import timedelta
from unittest import mock

import django
from django.utils import timezone

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "djangoexact.settings")
os.environ.setdefault("DJANGO_DEBUG", "True")
django.setup()

from api.reports.cache import INVENTORY_SCHEMA_VERSION, load_emissions_from_cache  # noqa: E402
from api.services import finalization  # noqa: E402
from math_model.no_time_dependency_final.ghg_emissions_classes import BreakdownTypes  # noqa: E402

LEGACY_ROWS = [
    {"activity": "Biomass", "gas_type": {"name": "CO2"}, "value": 900.0},
    {"activity": "Fuel", "gas_type": {"name": "CO2"}, "value": 10.0},
]
LEGACY = {
    BreakdownTypes.ACTIVITY_GAS: {"inventory": LEGACY_ROWS},
    BreakdownTypes.GAS: {"inventory": [{"gas_type": {"name": "CO2"}, "value": 910.0}]},
    BreakdownTypes.ACTIVITY: {"inventory": [{"activity": "Biomass", "value": 900.0}, {"activity": "Fuel", "value": 10.0}]},
    BreakdownTypes.TOTAL: {"inventory": 910.0},
}
BY_GAS = [
    {"gas_type": {"name": "CO2"}, "kind": "stock", "value": 900.0},
    {"gas_type": {"name": "CO2"}, "kind": "emission", "value": 10.0},
]
N2O_SOIL_ROWS = [{"activity": "Soil CO2 Change", "gas_type": {"name": "N2O"}, "value": 500.0}]
# Modules whose inventory rows changed in this release: forest soil gas, rice soil and CH4, coastal wetland stocks.
CHANGED_MODULES = ("ForestManagement", "FloodedRice", "CoastalWetland")


def module_of(class_name):
    """A mock module whose type(module).__name__ is class_name, as the cache checks read it."""
    return type(class_name, (mock.Mock,), {})()


def live_module(cached, abg_rows=LEGACY_ROWS, class_name="Mock", **abg):
    module = module_of(class_name)
    module.get_cached_results.side_effect = lambda by: cached[by]
    module.cached_results_by_activity_by_gas = {"inventory": abg_rows, **abg}
    return module


def frozen_row():
    row = mock.Mock()
    row.results.side_effect = lambda by: LEGACY[by]
    row.results_by_activity_by_gas = LEGACY[BreakdownTypes.ACTIVITY_GAS]
    return row


@mock.patch("api.services.finalization.compute_module_results")
class ModuleResultsInventoryKindTestCase(unittest.TestCase):
    def results(self, module, by, frozen=None):
        with mock.patch("api.services.finalization.frozen_result", return_value=frozen):
            return finalization.module_results(module, by)[0]

    def test_legacy_live_cache_by_gas_is_regrouped_with_kind(self, compute):
        self.assertEqual(self.results(live_module(LEGACY), BreakdownTypes.GAS)["inventory"], BY_GAS)
        compute.assert_not_called()

    def test_legacy_live_cache_by_activity_gas_gains_kind(self, compute):
        rows = self.results(live_module(LEGACY), BreakdownTypes.ACTIVITY_GAS)["inventory"]
        self.assertEqual([(r["activity"], r["kind"]) for r in rows], [("Biomass", "stock"), ("Fuel", "emission")])

    def test_by_activity_gains_kind_and_total_stays_a_number(self, compute):
        rows = self.results(live_module(LEGACY), BreakdownTypes.ACTIVITY)["inventory"]
        self.assertEqual({r["activity"]: r["kind"] for r in rows}, {"Biomass": "stock", "Fuel": "emission"})
        self.assertEqual(self.results(live_module(LEGACY), BreakdownTypes.TOTAL)["inventory"], 910.0)

    def test_stored_cache_is_not_mutated(self, compute):
        self.results(live_module(LEGACY), BreakdownTypes.ACTIVITY_GAS)
        self.assertNotIn("kind", LEGACY_ROWS[0])

    def test_frozen_snapshot_is_filled_never_recalculated(self, compute):
        self.assertEqual(self.results(mock.Mock(), BreakdownTypes.GAS, frozen=frozen_row())["inventory"], BY_GAS)
        compute.assert_not_called()

    def test_live_cache_written_before_a_module_inventory_fix_is_recalculated(self, compute):
        fresh = {"inventory": BY_GAS}
        compute.return_value = {"total": {}, "by_activity": {}, "by_gas": fresh, "by_activity_by_gas": {}}
        for class_name in CHANGED_MODULES:
            with self.subTest(class_name):
                module = live_module(LEGACY, abg_rows=N2O_SOIL_ROWS, class_name=class_name)
                self.assertIs(self.results(module, BreakdownTypes.GAS), fresh)
                compute.assert_called_with(module)

    def test_live_cache_written_after_the_fixes_is_served(self, compute):
        for class_name in CHANGED_MODULES:
            with self.subTest(class_name):
                module = live_module(LEGACY, class_name=class_name, inventory_schema=INVENTORY_SCHEMA_VERSION)
                self.assertEqual(self.results(module, BreakdownTypes.GAS)["inventory"], BY_GAS)
        compute.assert_not_called()


class ComputeModuleResultsTestCase(unittest.TestCase):
    def test_cached_rows_record_the_inventory_schema(self):
        """Without it, the endpoint would take its own fresh cache for a stale one and recalculate every time."""
        calculator = mock.Mock()
        calculator.return_value.calculate.return_value = (mock.Mock(), mock.Mock())
        calculator.return_value.math_w = calculator.return_value.math_wo = None
        calculator.return_value.results_extra = {}
        with (
            mock.patch("api.calculators.CalculatorFactory") as factory,
            mock.patch("api.calculators.Result"),
            mock.patch("api.serializers.DynamicResultFactory") as serializer,
        ):
            factory.return_value.get_calculator.return_value = calculator
            serializer.create.side_effect = lambda *args, **kwargs: mock.Mock(data={})
            computed = finalization.compute_module_results(mock.Mock())
        self.assertEqual(computed["by_activity_by_gas"]["inventory_schema"], INVENTORY_SCHEMA_VERSION)


class FreezeProjectInventoryTestCase(unittest.TestCase):
    """Finalizing reuses the live cache, except one written before its module's inventory rows were fixed."""

    def frozen_inventory(self, cached_rows, class_name="ForestManagement", **abg):
        cached = {"inventory": cached_rows, **abg}
        fresh = {"inventory": [{"activity": "Soil CO2 Change", "gas_type": {"name": "CO2"}, "kind": "stock", "value": 500.0}]}
        now = timezone.now()
        module = module_of(class_name)
        module.configure_mock(last_modified=now - timedelta(days=1), last_cached_at=now, cached_units_breakdown={"w": [], "wo": []})
        module.cached_results_total = module.cached_results_by_activity = module.cached_results_by_gas = module.cached_results_by_activity_by_gas = cached
        with (
            mock.patch.multiple(finalization, iter_result_modules=lambda project: [module], is_ready_for_results=lambda module: True, freeze_report_data=mock.Mock()),
            mock.patch.object(finalization, "ContentType"),
            mock.patch.object(finalization, "_models") as models,
            mock.patch.object(finalization, "compute_module_results", return_value={"total": fresh, "by_activity": fresh, "by_gas": fresh, "by_activity_by_gas": fresh, "units": None}),
        ):
            finalization.freeze_project(mock.Mock())
        return models.return_value.FinalizedModuleResult.call_args.kwargs["results_by_activity_by_gas"]["inventory"]

    def test_soil_stock_under_n2o_is_recalculated_before_freezing(self):
        self.assertEqual([row["gas_type"]["name"] for row in self.frozen_inventory(N2O_SOIL_ROWS)], ["CO2"])

    def test_rice_and_coastal_wetland_caches_before_the_fixes_are_recalculated_before_freezing(self):
        for class_name in ("FloodedRice", "CoastalWetland"):
            with self.subTest(class_name):
                self.assertEqual([row["gas_type"]["name"] for row in self.frozen_inventory(LEGACY_ROWS, class_name)], ["CO2"])

    def test_caches_after_the_fixes_and_of_other_modules_are_frozen_as_they_are(self):
        self.assertEqual(self.frozen_inventory(LEGACY_ROWS, inventory_schema=INVENTORY_SCHEMA_VERSION), LEGACY_ROWS)
        self.assertEqual(self.frozen_inventory(LEGACY_ROWS, "Livestock"), LEGACY_ROWS)


class ReportCacheInventoryTestCase(unittest.TestCase):
    def loaded(self, class_name, **abg):
        module = module_of(class_name)
        module.project.is_finalized = False
        module.is_cached_results_valid.return_value = True
        module.cached_results_by_activity_by_gas = {"balance": [], "total_w": [], "total_wo": [], "inventory": LEGACY_ROWS, **abg}
        return load_emissions_from_cache(module)

    def test_report_cache_written_before_a_module_inventory_fix_is_recalculated(self):
        for class_name in CHANGED_MODULES:
            with self.subTest(class_name):
                self.assertIsNone(self.loaded(class_name, inventory_schema=2))
                self.assertIsNotNone(self.loaded(class_name, inventory_schema=INVENTORY_SCHEMA_VERSION))

    def test_report_cache_of_other_modules_is_served(self):
        self.assertIsNotNone(self.loaded("Livestock"))


if __name__ == "__main__":
    unittest.main()
