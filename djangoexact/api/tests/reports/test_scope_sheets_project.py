"""Scope sheets of a real project: an annual cropland, an Energy module with a diesel and an electricity entry, and
a Storage module whose entry is calculated only for the scope sheets.

Run with:
    python manage.py test api.tests.reports.test_scope_sheets_project
"""
from __future__ import annotations

from io import BytesIO
from unittest.mock import patch

import openpyxl as pxl

import api.models as models
from api.reports import generate_excel_report, scope_rows
from api.reports.constants import (
    DATA_COL_START,
    ROW_CUMULATIVE_BALANCE,
    WS_RESULTS,
    WS_RESULTS_WITH,
    WS_RESULTS_WITHOUT,
    WS_SHADOW_PRICE,
)
from api.reports.scopes_sheet import (
    ASSIGNMENT_FIRST_DATA_ROW,
    RESULTS_FIRST_BLOCK_ROW,
    WS_RESULTS_BY_SCOPE,
    WS_SCOPE_ASSIGNMENT,
    WS_SCOPE_LISTS,
    AssignmentCol,
)
from api.tests.factories import StorageEntryFactory
from api.tests.unit.factories import UnitTestAnnualCroplandFactory
from api.tests.unit.utils import APITestCaseMixin

DIESEL = "Gasoil/Diesel Oil"
STORAGE_ENTRY = "Cold store"
ELECTRICITY_EF = 0.5
TRANSMISSION_LOSS = 0.2
TOLERANCE_TCO2E = 1e-6


class ProjectScopeSheetsTests(APITestCaseMixin):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.create_project().status_code, 201)
        self.project = models.Project.objects.get(name=self.project_data["name"])
        module_types = [
            models.ModuleType.objects.get(class_name=name) for name in ("AnnualCropland", "Energy", "Storage")
        ]
        response = self.create_activity(self.project, self.user, module_types)
        self.assertEqual(response.status_code, 200, response.data)
        activity = models.Activity.objects.get(id=response.data["id"])

        cropland = models.AnnualCropland.objects.get(activity=activity)
        response = self.edit_module(cropland, self.user, UnitTestAnnualCroplandFactory.get_validated_data())
        self.assertEqual(response.status_code, 200, response.data)

        diesel = models.FuelType.objects.get(fuel_use_type__name_en="Stationary", name_en=DIESEL)
        energy = models.Energy.objects.get(activity=activity)
        for fuel in (diesel, models.FuelType.objects.filter(name_en="Electricity").first()):
            response = self.create_submodule(models.EnergyEntry, self.user, {"parent": energy.pk})
            self.assertEqual(response.status_code, 201, response.data)
            entry = models.EnergyEntry.objects.get(id=response.data["id"])
            data = {f"fuel_type_{s}": fuel.pk for s in ("start", "w", "wo")}
            data |= {"quantity_consumed_per_year_start": 100, "quantity_consumed_per_year_w": 150,
                     "quantity_consumed_per_year_wo": 100}
            # The project country may lack an electricity EF row.
            data |= {f"electricity_ef_t2_{s}": ELECTRICITY_EF for s in ("start", "w", "wo")}
            data |= {f"transmission_loss_t2_{s}": TRANSMISSION_LOSS for s in ("start", "w", "wo")}
            response = self.edit_module(entry, self.user, data)
            self.assertEqual(response.status_code, 200, response.data)

        storage = models.Storage.objects.get(activity=activity)
        # Diesel is pinned: the factory may pick Electricity or Renewable, which emit no fuel flux.
        StorageEntryFactory(parent=storage, name=STORAGE_ENTRY,
                            fuel_type_start=diesel, fuel_type_w=diesel, fuel_type_wo=diesel, is_refrigerant_used=True)
        # A parent module has no fields of its own, but finalizing requires it to be ready. Set after the entry,
        # whose save re-saves the parent from its stale in-memory copy.
        models.Storage.objects.filter(pk=storage.pk).update(status=models.StatusType.objects.get(name_en="READY"))

    def scope_rows_of_report(self) -> tuple[list[dict], float, pxl.Workbook]:
        """The Scope Assignment rows, the Results cumulative balance and the workbook of a fresh report."""
        with patch.object(scope_rows.log, "warning") as warning:
            data = generate_excel_report(models.Project.objects.get(pk=self.project.pk))
        drift = [c for c in warning.call_args_list if "differs" in c.args[0]]
        self.assertFalse(drift, "entries must add up to their module")
        wb = pxl.load_workbook(BytesIO(data))
        self.results = pxl.load_workbook(BytesIO(data), data_only=True)
        rows = [
            {"row": row[0].row, **{column: row[column - 1].value for column in AssignmentCol}}
            for row in wb[WS_SCOPE_ASSIGNMENT].iter_rows(min_row=ASSIGNMENT_FIRST_DATA_ROW)
        ]
        year_count = self.project.last_year_of_accounting - self.project.start_year_of_activities
        balance = wb[WS_RESULTS].cell(row=ROW_CUMULATIVE_BALANCE, column=DATA_COL_START + year_count - 1).value
        return rows, balance, wb

    def assert_rows_reconcile(self, rows: list[dict], cumulative_balance: float) -> None:
        with_net = sum(r[AssignmentCol.EMISSIONS_W] + r[AssignmentCol.REMOVALS_W] for r in rows)
        without_net = sum(r[AssignmentCol.EMISSIONS_WO] + r[AssignmentCol.REMOVALS_WO] for r in rows)
        self.assertAlmostEqual(with_net - without_net, cumulative_balance, delta=TOLERANCE_TCO2E)

    @staticmethod
    def entry_rows(rows: list[dict], fragment: str) -> list[dict]:
        return [r for r in rows if fragment in str(r[AssignmentCol.ENTRY])]

    def test_scope_rows_reconcile_with_the_results_balance_and_carry_the_catalog_scopes(self):
        rows, cumulative_balance, wb = self.scope_rows_of_report()
        self.assert_rows_reconcile(rows, cumulative_balance)

        diesel, electricity = self.entry_rows(rows, DIESEL), self.entry_rows(rows, "Electricity")
        self.assertTrue(diesel and electricity, [r[AssignmentCol.ENTRY] for r in rows])
        self.assertEqual({r[AssignmentCol.SCOPE] for r in diesel}, {"Scope 1"})
        consumption, losses = electricity
        self.assertEqual([r[AssignmentCol.SCOPE] for r in (consumption, losses)], ["Scope 2", "Scope 3"])
        for column in (AssignmentCol.EMISSIONS_W, AssignmentCol.EMISSIONS_WO):
            self.assertAlmostEqual(losses[column] / consumption[column], TRANSMISSION_LOSS)
        self.assertEqual(self.choices(wb, diesel), ["Scope 1", "Scope 3", "Outside scopes"])
        self.assertEqual(self.choices(wb, [losses]), ["Scope 3", "Outside scopes"])

        storage_fuel = [r for r in self.entry_rows(rows, STORAGE_ENTRY) if r[AssignmentCol.FLUX] == "Fuel"]
        self.assertTrue(storage_fuel, [r[AssignmentCol.ENTRY] for r in rows])
        refrigerant = [r for r in rows if r[AssignmentCol.FLUX] == "Storage"]
        self.assertTrue(refrigerant)
        self.assertEqual({r[AssignmentCol.GAS] for r in refrigerant}, {scope_rows.REFRIGERANT_GAS_LABEL})

        cropland_title = models.ModuleType.objects.get(class_name="AnnualCropland").name
        land = [r for r in rows if r[AssignmentCol.MODULE] == cropland_title]
        self.assertTrue(land)
        self.assertEqual({r[AssignmentCol.SCOPE] for r in land}, {"Scope 1"})
        self.assertEqual(self.choices(wb, land), ["Scope 1", "Outside scopes"])

    @staticmethod
    def choices(wb: pxl.Workbook, rows: list[dict]) -> list[str]:
        """The dropdown list of the rows' Scope cells, which must all share one list."""
        cells = {f"F{r['row']}" for r in rows}
        lists = {dv.formula1 for dv in wb[WS_SCOPE_ASSIGNMENT].data_validations.dataValidation
                 if cells & {rng.coord for rng in dv.sqref.ranges}}
        assert len(lists) == 1, lists
        return [cell.value for (cell,) in wb[WS_SCOPE_LISTS][lists.pop().split("!")[1].replace("$", "")]]

    def test_links_open_the_flux_modules_block_on_both_results_sheets(self):
        rows, _, wb = self.scope_rows_of_report()
        ws = wb[WS_SCOPE_ASSIGNMENT]
        for r in rows:
            for column, sheet in ((AssignmentCol.RESULTS_W_LINK, WS_RESULTS_WITH),
                                  (AssignmentCol.RESULTS_WO_LINK, WS_RESULTS_WITHOUT)):
                location = ws.cell(row=r["row"], column=column).hyperlink.location
                target_sheet, target = location.rsplit("!", 1)
                self.assertEqual(target_sheet.strip("'"), sheet)
                self.assertEqual(wb[sheet][target].value, r[AssignmentCol.MODULE], location)

    def test_finalized_project_reports_the_same_rows_from_its_frozen_snapshots(self):
        live_rows, _, _ = self.scope_rows_of_report()
        project = models.Project.objects.get(pk=self.project.pk)
        project.is_finalized = True
        project.save()

        frozen_rows, cumulative_balance, _ = self.scope_rows_of_report()
        self.assert_rows_reconcile(frozen_rows, cumulative_balance)
        self.assertTrue(self.entry_rows(frozen_rows, STORAGE_ENTRY), "entries must come from their frozen snapshots")
        key = [AssignmentCol.ENTRY, AssignmentCol.FLUX, AssignmentCol.GAS, AssignmentCol.SCOPE]
        self.assertEqual([[r[c] for c in key] for r in frozen_rows], [[r[c] for c in key] for r in live_rows])
        for live, frozen in zip(live_rows, frozen_rows):
            for column in (AssignmentCol.EMISSIONS_W, AssignmentCol.REMOVALS_W,
                           AssignmentCol.EMISSIONS_WO, AssignmentCol.REMOVALS_WO):
                self.assertAlmostEqual(frozen[column], live[column], delta=TOLERANCE_TCO2E)

    def test_every_formula_is_stored_with_its_result(self):
        # Excel's Protected View and previews do not calculate: a formula saved without a result reads as blank.
        _, cumulative_balance, wb = self.scope_rows_of_report()
        formulas = [cell for ws in wb for row in ws.iter_rows() for cell in row if cell.data_type == "f"]
        self.assertEqual({cell.parent.title for cell in formulas}, {WS_RESULTS_BY_SCOPE, WS_SHADOW_PRICE})
        for cell in formulas:
            result = self.results[cell.parent.title][cell.coordinate].value
            self.assertIsInstance(result, (int, float), f"{cell.parent.title}!{cell.coordinate} {cell.value}")

        # The project block's scope rows (emissions + removals, with minus without) still add up to the balance.
        ws = self.results[WS_RESULTS_BY_SCOPE]
        first = RESULTS_FIRST_BLOCK_ROW + 2
        with_w, without = 0.0, 0.0
        for row in ws.iter_rows(min_row=first, max_row=first + 3):
            with_w += row[1].value + row[2].value
            without += row[3].value + row[4].value
        self.assertAlmostEqual(with_w - without, cumulative_balance, delta=TOLERANCE_TCO2E)
