"""GHG Protocol scope sheets of the Excel report: "Scope Assignment", "Results by Scope" and the hidden "Scope Lists".

The rows come from `scope_rows`. Results by Scope only holds SUMIFS formulas over Scope Assignment, so a scope
picked in a dropdown moves its row's totals, in both scenarios at once.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Mapping, Sequence

from openpyxl import Workbook
from openpyxl.styles import Font, Protection
from openpyxl.utils import absolute_coordinate, get_column_letter, quote_sheetname
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.worksheet import Worksheet

from api.scopes import Scope
from api.utilities import ScenarioTypes

from .constants import WS_RESULTS_WITH, WS_RESULTS_WITHOUT
from .data_types import ProjectResult
from .excel_manager import write_formula_cell, write_literal_cell
from .scope_rows import REPORTED_SCENARIOS, ActivitySets, Gross, ScopeRow, build_scope_rows, collect_activity_sets

WS_SCOPE_ASSIGNMENT = "Scope Assignment"
WS_RESULTS_BY_SCOPE = "Results by Scope"
WS_SCOPE_LISTS = "Scope Lists"

SCOPE_LABELS: dict[Scope, str] = {
    Scope.SCOPE_1: "Scope 1",
    Scope.SCOPE_2: "Scope 2",
    Scope.SCOPE_3: "Scope 3",
    Scope.OUTSIDE_SCOPES: "Outside scopes",
    Scope.UNASSIGNED: "Unassigned",
}
ALWAYS_REPORTED_SCOPES = (Scope.SCOPE_1, Scope.SCOPE_2, Scope.SCOPE_3, Scope.OUTSIDE_SCOPES)
SCENARIO_LABELS = {ScenarioTypes.WITH: "With project", ScenarioTypes.WITHOUT: "Without project"}
# The Results sheet each scenario's rows link to.
RESULTS_SHEETS = {ScenarioTypes.WITH: WS_RESULTS_WITH, ScenarioTypes.WITHOUT: WS_RESULTS_WITHOUT}


class AssignmentCol(IntEnum):
    """Columns of the Scope Assignment sheet. The last one is a hidden helper key for the SUMIFS formulas."""

    ACTIVITY = 1
    MODULE = 2
    ENTRY = 3
    FLUX = 4
    GAS = 5
    SCOPE = 6
    DEFAULT_SCOPE = 7
    EMISSIONS_W = 8
    REMOVALS_W = 9
    EMISSIONS_WO = 10
    REMOVALS_WO = 11
    RESULTS_W_LINK = 12
    RESULTS_WO_LINK = 13
    NOTE = 14
    ACTIVITY_INDEX = 15


# The emissions and removals column of each scenario.
SCENARIO_COLUMNS = {
    ScenarioTypes.WITH: (AssignmentCol.EMISSIONS_W, AssignmentCol.REMOVALS_W),
    ScenarioTypes.WITHOUT: (AssignmentCol.EMISSIONS_WO, AssignmentCol.REMOVALS_WO),
}
LINK_COLUMNS = {ScenarioTypes.WITH: AssignmentCol.RESULTS_W_LINK, ScenarioTypes.WITHOUT: AssignmentCol.RESULTS_WO_LINK}


# (header, column width)
ASSIGNMENT_COLUMNS = {
    AssignmentCol.ACTIVITY: ("Activity", 24),
    AssignmentCol.MODULE: ("Module", 20),
    AssignmentCol.ENTRY: ("Entry", 28),
    AssignmentCol.FLUX: ("Flux", 30),
    AssignmentCol.GAS: ("Gas", 18),
    AssignmentCol.SCOPE: ("Scope", 15),
    AssignmentCol.DEFAULT_SCOPE: ("Default scope", 15),
    AssignmentCol.EMISSIONS_W: ("With: emissions (tCO2e)", 23),
    AssignmentCol.REMOVALS_W: ("With: removals (tCO2e)", 23),
    AssignmentCol.EMISSIONS_WO: ("Without: emissions (tCO2e)", 26),
    AssignmentCol.REMOVALS_WO: ("Without: removals (tCO2e)", 26),
    AssignmentCol.RESULTS_W_LINK: (WS_RESULTS_WITH, 16),
    AssignmentCol.RESULTS_WO_LINK: (WS_RESULTS_WITHOUT, 18),
    AssignmentCol.NOTE: ("Note", 60),
    AssignmentCol.ACTIVITY_INDEX: ("Activity index", 14),
}
HELPER_COLUMNS = (AssignmentCol.ACTIVITY_INDEX,)

ASSIGNMENT_TITLE = (
    "GHG Protocol scope of each flux, over the years of the Results sheet. Emissions are the positive yearly values, "
    "removals the negative ones."
)
DEFAULT_SCOPES_NOTE = (
    "Default scopes are assigned assuming that all activities entered in the EX-ACT assessment are primary activities "
    "within the project's ownership and operational control. These assignments can be modified below."
)
GROSS_SPLIT_NOTE = (
    "A flux has two rows when its scope differs between the scenarios (for example a diesel pump replaced by an "
    "electric one). Gross figures are split per entry, so entries of opposite sign in the same year show larger "
    "emissions and removals than netting them at module level would. The Results links open the flux's module."
)
PROTECTION_NOTE = (
    "This sheet is protected (no password) only to prevent accidental edits; click Enable Editing if Excel shows it, "
    "then pick a scope in the Scope column. EX-ACT holds the authoritative values: choices made in this file are not "
    "saved back to EX-ACT."
)
ASSIGNMENT_INTRO = (ASSIGNMENT_TITLE, DEFAULT_SCOPES_NOTE, GROSS_SPLIT_NOTE, PROTECTION_NOTE)
ASSIGNMENT_ROW_HEADER = len(ASSIGNMENT_INTRO) + 1
ASSIGNMENT_FIRST_DATA_ROW = ASSIGNMENT_ROW_HEADER + 1
NO_ROWS_NOTE = "This project has no emissions or removals to assign to a scope."
DROPDOWN_ERROR_TITLE = "Scope not allowed"
DROPDOWN_ERROR = "Pick one of the scopes offered in the list for this flux."

RESULTS_BY_SCOPE_TITLE = (
    "Gross emissions and removals by GHG Protocol scope (tCO2e), summed from the Scope Assignment sheet."
)
# Each scenario block of a Results by Scope row: emissions, then removals.
SCENARIO_VALUE_HEADERS = ("Emissions", "Removals")
COLUMNS_PER_SCENARIO = len(SCENARIO_VALUE_HEADERS)
FIRST_VALUE_COLUMN = 2
LAST_VALUE_COLUMN = FIRST_VALUE_COLUMN + COLUMNS_PER_SCENARIO * len(REPORTED_SCENARIOS) - 1
RESULTS_HEADERS = (
    "Scope",
    *(f"{SCENARIO_LABELS[scenario]}: {header}" for scenario in REPORTED_SCENARIOS for header in SCENARIO_VALUE_HEADERS),
)
RESULTS_FIRST_BLOCK_ROW = 3
PROJECT_BLOCK_TITLE = "Project"
BY_ACTIVITY_TITLE = "By activity"
SECTION_TITLE_FONT_SIZE = 13
NUMBER_FORMAT = "#,##0.00"

Criteria = Sequence[tuple[AssignmentCol, str | int]]
ModuleRows = Mapping[str, Sequence[int]]
"""Title row of each module on a Results sheet, by sheet name, in report order (`ModuleSets.index` - 1)."""


def scope_choices(row: ScopeRow) -> tuple[Scope, ...]:
    """The scopes offered for a row: its rule's, plus "Outside scopes" on every flux."""
    allowed = row.rule.allowed
    return allowed if Scope.OUTSIDE_SCOPES in allowed else (*allowed, Scope.OUTSIDE_SCOPES)


def scope_list_ranges(rows: Sequence[ScopeRow]) -> dict[tuple[Scope, ...], str]:
    """The Scope Lists range of each distinct choice set, one column per set in order of appearance.

    Dropdowns read a range, not an inline list: inline lists are capped at 255 characters and split on commas.
    """
    ranges: dict[tuple[Scope, ...], str] = {}
    for row in rows:
        choices = scope_choices(row)
        if choices not in ranges:
            letter = get_column_letter(len(ranges) + 1)
            coordinates = absolute_coordinate(f"{letter}1:{letter}{len(choices)}")
            ranges[choices] = f"{quote_sheetname(WS_SCOPE_LISTS)}!{coordinates}"
    return ranges


def _write_scope_lists(wb: Workbook, list_ranges: dict[tuple[Scope, ...], str]) -> None:
    ws = wb.create_sheet(WS_SCOPE_LISTS)
    ws.sheet_state = "hidden"
    for column, choices in enumerate(list_ranges, start=1):
        for row_number, scope in enumerate(choices, start=1):
            ws.cell(row=row_number, column=column, value=SCOPE_LABELS[scope])


def _write_results_link(ws: Worksheet, row_number: int, column: int, sheet: str, target_row: int) -> None:
    cell = ws.cell(row=row_number, column=column, value=f"Row {target_row}")
    cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"{quote_sheetname(sheet)}!A{target_row}")
    cell.style = "Hyperlink"


def _write_assignment_row(ws: Worksheet, row_number: int, row: ScopeRow, module_rows: ModuleRows) -> None:
    rule = row.rule
    for column, text in (
        (AssignmentCol.ACTIVITY, row.activity_title),
        (AssignmentCol.MODULE, row.module_title),
        (AssignmentCol.ENTRY, row.entry_label),
        (AssignmentCol.FLUX, row.flux_label),
        (AssignmentCol.GAS, row.gas_label),
        (AssignmentCol.NOTE, rule.note),
    ):
        write_literal_cell(ws, row_number, column, str(text))
    ws.cell(row=row_number, column=AssignmentCol.SCOPE, value=SCOPE_LABELS[rule.default])
    ws.cell(row=row_number, column=AssignmentCol.DEFAULT_SCOPE, value=SCOPE_LABELS[rule.default])
    for scenario, columns in SCENARIO_COLUMNS.items():
        gross = row.gross[scenario]
        for column, value in zip(columns, (gross.emissions, gross.removals)):
            ws.cell(row=row_number, column=column, value=value).number_format = NUMBER_FORMAT
        sheet = RESULTS_SHEETS[scenario]
        title_rows = module_rows.get(sheet, ())
        if row.module_index <= len(title_rows):
            _write_results_link(ws, row_number, LINK_COLUMNS[scenario], sheet, title_rows[row.module_index - 1])
    ws.cell(row=row_number, column=AssignmentCol.ACTIVITY_INDEX, value=row.activity_index)


def _write_assignment(
    wb: Workbook, rows: Sequence[ScopeRow], list_ranges: dict[tuple[Scope, ...], str], module_rows: ModuleRows
) -> int:
    """Write the Scope Assignment sheet and return its last data row (the bound of every SUMIFS range)."""
    ws = wb.create_sheet(WS_SCOPE_ASSIGNMENT)
    for row_number, text in enumerate(ASSIGNMENT_INTRO, start=1):
        ws.cell(row=row_number, column=1, value=text)
    ws.cell(row=1, column=1).font = Font(bold=True)
    for column, (header, width) in ASSIGNMENT_COLUMNS.items():
        ws.cell(row=ASSIGNMENT_ROW_HEADER, column=column, value=header).font = Font(bold=True)
        ws.column_dimensions[get_column_letter(column)].width = width
    for column in HELPER_COLUMNS:
        ws.column_dimensions[get_column_letter(column)].hidden = True
    ws.freeze_panes = ws.cell(row=ASSIGNMENT_FIRST_DATA_ROW, column=1)

    if not rows:
        ws.cell(row=ASSIGNMENT_FIRST_DATA_ROW, column=1, value=NO_ROWS_NOTE)

    validations = {
        choices: DataValidation(
            type="list", formula1=reference, allow_blank=False,
            showErrorMessage=True, errorTitle=DROPDOWN_ERROR_TITLE, error=DROPDOWN_ERROR,
        )
        for choices, reference in list_ranges.items()
    }
    for row_number, row in enumerate(rows, start=ASSIGNMENT_FIRST_DATA_ROW):
        _write_assignment_row(ws, row_number, row, module_rows)
        scope_cell = ws.cell(row=row_number, column=AssignmentCol.SCOPE)
        scope_cell.protection = Protection(locked=False)
        validations[scope_choices(row)].add(scope_cell)
    for validation in validations.values():
        ws.add_data_validation(validation)
    ws.protection.sheet = True
    return ASSIGNMENT_FIRST_DATA_ROW + max(len(rows), 1) - 1


def sumifs_formula(sum_column: AssignmentCol, criteria: Criteria, last_row: int) -> str:
    """SUMIFS over bounded absolute Scope Assignment ranges, keyed on our own codes and labels only.

    User-entered names never become criteria: SUMIFS reads * ? < > = in a criterion as operators or wildcards.
    """
    def column_range(column: AssignmentCol) -> str:
        letter = get_column_letter(column)
        coordinates = absolute_coordinate(f"{letter}{ASSIGNMENT_FIRST_DATA_ROW}:{letter}{last_row}")
        return f"{quote_sheetname(WS_SCOPE_ASSIGNMENT)}!{coordinates}"

    def criterion(value: str | int) -> str:
        return f'"{value}"' if isinstance(value, str) else str(value)

    arguments = [column_range(sum_column)]
    for column, value in criteria:
        arguments += [column_range(column), criterion(value)]
    return f"=SUMIFS({','.join(arguments)})"


def _write_results_block(
    ws: Worksheet, first_row: int, title: str, criteria: Criteria, rows: Sequence[ScopeRow],
    scopes: Sequence[Scope], last_row: int,
) -> int:
    """Write one block (title, headers, a row per scope); returns its last scope row.

    `rows` are the rows that match `criteria`: they give the formulas' results.
    """
    write_literal_cell(ws, first_row, 1, title).font = Font(bold=True)
    for column, header in enumerate(RESULTS_HEADERS, start=1):
        ws.cell(row=first_row + 1, column=column, value=header).font = Font(bold=True)
    first_scope_row = first_row + 2
    for row_number, scope in enumerate(scopes, start=first_scope_row):
        ws.cell(row=row_number, column=1, value=SCOPE_LABELS[scope])
        scope_rows = [row for row in rows if row.rule.default is scope]
        keys = [(AssignmentCol.SCOPE, SCOPE_LABELS[scope]), *criteria]
        for block, scenario in enumerate(REPORTED_SCENARIOS):
            first_column = FIRST_VALUE_COLUMN + block * COLUMNS_PER_SCENARIO
            total = Gross(
                sum(row.gross[scenario].emissions for row in scope_rows),
                sum(row.gross[scenario].removals for row in scope_rows),
            )
            values = (total.emissions, total.removals)
            for offset, (column, value) in enumerate(zip(SCENARIO_COLUMNS[scenario], values)):
                formula = sumifs_formula(column, keys, last_row)
                write_formula_cell(ws, row_number, first_column + offset, formula, value).number_format = NUMBER_FORMAT
    return first_scope_row + len(scopes) - 1


def _write_section_title(ws: Worksheet, row: int, title: str) -> None:
    ws.cell(row=row, column=1, value=title).font = Font(bold=True, size=SECTION_TITLE_FONT_SIZE)


def _write_results_by_scope(
    wb: Workbook, activities: Sequence[ActivitySets], rows: Sequence[ScopeRow], last_row: int
) -> None:
    ws = wb.create_sheet(WS_RESULTS_BY_SCOPE)
    ws.cell(row=1, column=1, value=RESULTS_BY_SCOPE_TITLE).font = Font(bold=True)
    ws.column_dimensions["A"].width = 34
    for column in range(FIRST_VALUE_COLUMN, LAST_VALUE_COLUMN + 1):
        ws.column_dimensions[get_column_letter(column)].width = 18
    has_unassigned = any(row.rule.default is Scope.UNASSIGNED for row in rows)
    scopes = (*ALWAYS_REPORTED_SCOPES, Scope.UNASSIGNED) if has_unassigned else ALWAYS_REPORTED_SCOPES

    last = _write_results_block(ws, RESULTS_FIRST_BLOCK_ROW, PROJECT_BLOCK_TITLE, [], rows, scopes, last_row)

    next_row = last + 2
    _write_section_title(ws, next_row, BY_ACTIVITY_TITLE)
    next_row += 1
    for activity in activities:
        criteria = [(AssignmentCol.ACTIVITY_INDEX, activity.index)]
        activity_rows = [row for row in rows if row.activity_index == activity.index]
        last = _write_results_block(ws, next_row, activity.title, criteria, activity_rows, scopes, last_row)
        next_row = last + 2


def write_scope_sheets(wb: Workbook, result: ProjectResult, module_rows: ModuleRows | None = None) -> None:
    """Append Scope Assignment, Results by Scope and the hidden Scope Lists to the report workbook.

    The year window is the Results sheet's: one column per year from the start year to the last year.
    `module_rows` gives the module title rows the Results - With / Without links point at; without it, no links.
    """
    activities = collect_activity_sets(result)
    rows = build_scope_rows(activities, year_count=result.last_year - result.start_year)
    list_ranges = scope_list_ranges(rows)
    assignment_last_row = _write_assignment(wb, rows, list_ranges, module_rows or {})
    _write_results_by_scope(wb, activities, rows, assignment_last_row)
    _write_scope_lists(wb, list_ranges)
