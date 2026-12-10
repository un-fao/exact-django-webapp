"""Results served from caches written before inventory rows had "kind" still carry it.

Live caches and frozen snapshots store inventory rows without "kind". The results endpoint fills
it at read time, so a response never mixes rows with and without it. A live cache still holding the
forest-management soil stock under N2O is recalculated instead. No database: modules are mocks.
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

from api.reports.cache import load_emissions_from_cache  # noqa: E402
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


def live_module(cached, abg_rows=LEGACY_ROWS):
    module = mock.Mock()
    module.get_cached_results.side_effect = lambda by: cached[by]
    module.cached_results_by_activity_by_gas = {"inventory": abg_rows}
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

    def test_live_cache_with_soil_stock_under_n2o_is_recalculated(self, compute):
        fresh = {"inventory": BY_GAS}
        compute.return_value = {"total": {}, "by_activity": {}, "by_gas": fresh, "by_activity_by_gas": {}}
        module = live_module(LEGACY, abg_rows=N2O_SOIL_ROWS)
        self.assertIs(self.results(module, BreakdownTypes.GAS), fresh)
        compute.assert_called_once_with(module)


class FreezeProjectInventoryTestCase(unittest.TestCase):
    """Finalizing reuses the live cache, except one still holding the forest-management soil stock under N2O."""

    def frozen_inventory(self, cached_rows):
        cached = {"inventory": cached_rows}
        fresh = {"inventory": [{"activity": "Soil CO2 Change", "gas_type": {"name": "CO2"}, "kind": "stock", "value": 500.0}]}
        now = timezone.now()
        module = mock.Mock(last_modified=now - timedelta(days=1), last_cached_at=now, cached_units_breakdown={"w": [], "wo": []})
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

    def test_other_valid_caches_are_frozen_as_they_are(self):
        self.assertEqual(self.frozen_inventory(LEGACY_ROWS), LEGACY_ROWS)


class ReportCacheInventoryTestCase(unittest.TestCase):
    def test_report_cache_with_soil_stock_under_n2o_is_recalculated(self):
        module = mock.Mock()
        module.project.is_finalized = False
        module.is_cached_results_valid.return_value = True
        module.cached_results_by_activity_by_gas = {"balance": [], "total_w": [], "total_wo": [], "inventory": N2O_SOIL_ROWS}
        self.assertIsNone(load_emissions_from_cache(module))
        module.cached_results_by_activity_by_gas["inventory"] = LEGACY_ROWS
        self.assertIsNotNone(load_emissions_from_cache(module))

    def test_report_cache_with_rice_soil_stock_under_som_is_recalculated(self):
        module = mock.Mock()
        module.project.is_finalized = False
        module.is_cached_results_valid.return_value = True
        som = {"activity": "Soil Organic Matter", "gas_type": {"name": "N2O"}, "value": 5000.0}
        module.cached_results_by_activity_by_gas = {"balance": [], "total_w": [], "total_wo": [], "inventory": [som]}
        self.assertIsNone(load_emissions_from_cache(module))
        som["value"] = 0
        self.assertIsNotNone(load_emissions_from_cache(module))


if __name__ == "__main__":
    unittest.main()
