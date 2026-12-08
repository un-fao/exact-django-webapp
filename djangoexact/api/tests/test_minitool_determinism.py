"""Minitool permutations feed ChangeRecord, which feeds the scenario builder.

They must not draw random project inputs (a random GWP set, implementation
period or country per permutation turned noise into "spread"), a capped run
must cover every axis, and a recompute must update rows in place.
"""
import itertools

from django.db.models import Count
from django.test import SimpleTestCase, TestCase

import api.tests.factories as factories
from api import models
from api.minitool import GrasslandProcessor, ModuleDataBuilderRegistry, PermutationComputer
from api.services.minitool_changes_import import import_changes_from_data
from minitool.models import ChangeRecord


class SpreadProductTest(SimpleTestCase):
    AXES = [list(range(4)), list(range(3)), list(range(12)), list(range(8)), list(range(6))]

    def test_visits_every_combination_once(self):
        combos = list(PermutationComputer._spread_product(self.AXES, stop_at=100))
        self.assertCountEqual(combos, itertools.product(*self.AXES))

    def test_uncapped_order_is_lexicographic(self):
        self.assertEqual(list(PermutationComputer._spread_product(self.AXES)), list(itertools.product(*self.AXES)))

    def test_capped_prefix_covers_every_axis(self):
        # Lexicographic order would keep only the first value of the leading axes.
        prefix = list(itertools.islice(PermutationComputer._spread_product(self.AXES, stop_at=100), 100))
        for axis, values in enumerate(self.AXES):
            self.assertEqual({c[axis] for c in prefix}, set(values), f"axis {axis}")


class ChangeRecordImportUpsertTest(TestCase):
    databases = {"default"}

    @staticmethod
    def _row(total):
        return {
            "module": "Grassland", "region": "Central Asia", "climate": "Tropical",
            "moisture": "Wet", "soil_type": "Sandy", "total": total,
            "grassland_management_type_start": "Non-Degraded",
            "grassland_management_type_w": "Improved Grassland",
            "grassland_management_type_wo": "Non-Degraded",
        }

    def test_recompute_updates_total_in_place(self):
        import_changes_from_data([self._row(-1.0)], "Grassland")
        import_changes_from_data([self._row(-2.5)], "Grassland")
        records = ChangeRecord.objects.filter(module_type="Grassland")
        self.assertEqual(records.count(), 1)
        self.assertEqual(records.get().total, -2.5)
        self.assertNotIn("total", records.get().csv_row_data)


class MinitoolDeterministicInputsTest(TestCase):
    databases = {"default"}

    def test_project_factory_pins_gwp_and_implementation_years(self):
        projects = [factories.ProjectFactory.build() for _ in range(10)]
        self.assertEqual({p.gw_potential_id for p in projects}, {factories.latest_gwp().pk})
        self.assertEqual({p.implementation_years for p in projects}, {1})
        self.assertEqual({p.capitalization_years for p in projects}, {19})
        self.assertIn("(AR6)", projects[0].gw_potential.name)

    def test_scenario_builder_assumptions_match_the_factory(self):
        # The scenario builder labels every figure with these and divides by
        # the accounting length for per-year values.
        from admin_scripts import scenario_utils as su
        project = factories.ProjectFactory.build()
        self.assertEqual(project.start_year_of_activities, su.ACCOUNTING_START)
        self.assertEqual(project.last_year_of_accounting, su.ACCOUNTING_END)
        self.assertEqual(project.implementation_years, su.IMPLEMENTATION_YEARS)
        self.assertEqual(project.implementation_years + project.capitalization_years, su.ACCOUNTING_YEARS)

    def test_create_project_picks_the_same_country_for_a_region(self):
        region = (
            models.Region.objects.filter(countries__ipcc_region__isnull=False)
            .annotate(n=Count("countries")).filter(n__gt=1).first()
        )
        self.assertIsNotNone(region, "seed data needs a region with several countries")
        climate = models.Climate.objects.first()
        processor = GrasslandProcessor(ModuleDataBuilderRegistry())
        countries = {
            processor.create_project(climate, None, None, region, factories).country_id
            for _ in range(10)
        }
        self.assertEqual(len(countries), 1)
