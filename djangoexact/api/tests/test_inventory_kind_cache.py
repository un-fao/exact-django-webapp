"""Results served from caches written before inventory rows had "kind" still carry it.

Live caches and frozen snapshots store inventory rows without "kind". The results endpoint fills
it at read time, so a response never mixes rows with and without it. No database: modules are mocks.
"""

import os
import unittest
from unittest import mock

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "djangoexact.settings")
os.environ.setdefault("DJANGO_DEBUG", "True")
django.setup()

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


def live_module(cached):
    module = mock.Mock()
    module.get_cached_results.side_effect = lambda by: cached[by]
    module.cached_results_by_activity_by_gas = cached[BreakdownTypes.ACTIVITY_GAS]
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


if __name__ == "__main__":
    unittest.main()
