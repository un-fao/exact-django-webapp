"""ExcelRenderer – renders a ProjectResult into Excel bytes.

All cell-writing logic lives here; no calculation is performed.
"""
from __future__ import annotations

import logging as log
from datetime import datetime
from itertools import accumulate, zip_longest

import openpyxl as pxl
from openpyxl.styles import PatternFill
from openpyxl.utils import get_column_letter

from .constants import (
    DATA_COL_START,
    INV_COL_ACTIVITY,
    INV_COL_GAS_TYPE,
    INV_COL_IPCC_CATEGORY,
    INV_COL_MODULE,
    INV_COL_VALUE,
    META_COL_COMMENT,
    META_COL_LABEL,
    META_COL_START,
    META_COL_TIER2,
    META_COL_WITH,
    META_COL_WITHOUT,
    ROW_CUMULATIVE_BALANCE,
    ROW_CUMULATIVE_HECTARES,
    ROW_CUMULATIVE_HEADS,
    ROW_CUMULATIVE_CATCH,
    ROW_FIRST_CATEGORY,
    ROW_HEADER_YEARS,
    ROW_NDC_FIRST,
    ROW_YEARLY_BALANCE,
    ROW_YEARLY_FLUX_W,
    ROW_YEARLY_FLUX_WO,
    SPC_NOMINAL_ROW,
    SPC_NPV_START_ROW,
    SPC_ROW_HEADER,
    SPC_ROW_WITH,
    SPC_ROW_WITH_HIGH,
    SPC_ROW_WITH_LOW,
    SPC_ROW_WO,
    SPC_ROW_WO_HIGH,
    SPC_ROW_WO_LOW,
    SUMMARY_CATEGORY_ROWS,
    SPC_ROW_YEAR,
    WS_ADDITIONAL_INDICATORS,
    WS_INDICATORS,
    WS_INVENTORY,
    WS_METADATA,
    WS_RESULTS,
    WS_RESULTS_WITH,
    WS_RESULTS_WITHOUT,
    WS_SHADOW_PRICE,
)
from .data_types import ActivityResult, ModuleResult, ProjectResult, ResultRow
from .excel_manager import ExcelFileManager, write_formula_cell, write_literal_cell
from .scopes_sheet import write_scope_sheets

_ORANGE = PatternFill(start_color="fce4d6", end_color="fce4d6", fill_type="solid")
_BLUE = PatternFill(start_color="d9e1f2", end_color="d9e1f2", fill_type="solid")
_BEIGE = PatternFill(start_color="ddd9c4", end_color="ddd9c4", fill_type="solid")
_RED = PatternFill(start_color="ffcccc", end_color="ffcccc", fill_type="solid")

_FILL_MAP = {
    "LIGHT_ORANGE": _ORANGE,
    "LIGHT_BLUE": _BLUE,
    "LIGHT_BEIGE": _BEIGE,
    "LIGHT_RED": _RED,
}


class ExcelRenderer:
    """Renders a ProjectResult into Excel bytes."""

    def __init__(self, result: ProjectResult) -> None:
        self.result = result
        self._manager = ExcelFileManager()

    def render(self) -> bytes:
        # Open the workbook once, write everything, then serialize once at the end.
        wb = self._manager.get_workbook()

        try:
            self._write_skeleton(wb)
            self._write_conditionality_summary(wb)

            for activity_result in self.result.activity_results:
                try:
                    self._write_activity(wb, activity_result)
                except Exception as e:
                    e.add_note(f"Activity: {activity_result.title}")
                    raise

            self._write_results_sheet(wb[WS_RESULTS], "", "balance")
            module_rows = {
                sheet: self._write_results_sheet(wb[sheet], suffix, "flux")
                for sheet, suffix in ((WS_RESULTS_WITH, "_w"), (WS_RESULTS_WITHOUT, "_wo"))
            }
            self._write_results_summary(wb)
            self._write_shadow_price(wb)
            self._write_inventory(wb)
            self._write_indicators(wb)
            write_scope_sheets(wb, self.result, module_rows)
        except Exception as e:
            e.add_note("While writing the Excel file (all calculations succeeded)")
            raise

        return self._manager.finalize()

    # -------------------------------------------------------------------------
    # Skeleton – project-level headers
    # -------------------------------------------------------------------------

    def _write_skeleton(self, wb: pxl.Workbook) -> None:
        r = self.result
        proj = r.project
        ws_res = wb[WS_RESULTS]
        ws_meta = wb[WS_METADATA]
        ws_ai = wb[WS_ADDITIONAL_INDICATORS]
        ws_inv = wb[WS_INVENTORY]

        # Balance-only Results rows; the header and category rows are written by _write_results_sheet.
        # They must exist before the activity blocks, which start at max_row + 1.
        ws_res.cell(row=ROW_CUMULATIVE_HECTARES, column=1, value="Cumulative Hectares Impacted").fill = _ORANGE
        ws_res.cell(row=ROW_CUMULATIVE_HEADS, column=1, value="Cumulative Heads Impacted").fill = _ORANGE
        ws_res.cell(row=ROW_CUMULATIVE_CATCH, column=1, value="Cumulative Catch Impacted").fill = _ORANGE
        ws_res.cell(row=ROW_YEARLY_FLUX_WO, column=1, value="Yearly flux - without (tCO2-eq)")
        ws_res.cell(row=ROW_YEARLY_FLUX_W, column=1, value="Yearly flux - with (tCO2-eq)")

        # Metadata headers
        ws_meta.cell(row=1, column=1, value="Report download date")
        ws_meta.cell(row=1, column=5, value="Tier 2")
        ws_meta.cell(row=1, column=6, value="Comments")
        ws_meta.cell(row=2, column=1, value="Project name")
        ws_meta.cell(row=3, column=1, value="Status")
        ws_meta.cell(row=4, column=1, value="Country")
        ws_meta.cell(row=5, column=1, value="Climate")
        ws_meta.cell(row=6, column=1, value="Moisture")
        ws_meta.cell(row=7, column=1, value="Soil type")
        ws_meta.cell(row=8, column=1, value="Implementation phase (years)")
        ws_meta.cell(row=9, column=1, value="Capitalization phase (years)")
        ws_meta.cell(row=10, column=1, value="Total duration of accounting (years)")
        ws_meta.cell(row=11, column=1, value="Global warming potential")
        ws_meta.cell(row=12, column=1, value="CO2")
        ws_meta.cell(row=13, column=1, value="CH4")
        ws_meta.cell(row=14, column=1, value="N2O")
        ws_meta.cell(row=15, column=1, value="Fossil CH4")

        ws_meta.cell(row=1, column=2, value=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        write_literal_cell(ws_meta, 2, 2, str(proj.name))
        write_literal_cell(ws_meta, 3, 2, proj.status.name if proj.status else "N/A")
        write_literal_cell(ws_meta, 4, 2, proj.country.name)
        write_literal_cell(ws_meta, 5, 2, proj.climate.name)
        write_literal_cell(ws_meta, 6, 2, proj.moisture.name)
        write_literal_cell(ws_meta, 7, 2, proj.soil_type.name)
        ws_meta.cell(row=8, column=2, value=proj.implementation_years)
        ws_meta.cell(row=9, column=2, value=proj.capitalization_years)
        ws_meta.cell(row=10, column=2, value=r.duration)
        write_literal_cell(ws_meta, 11, 2, proj.gwp.name)
        ws_meta.cell(row=12, column=2, value=proj.gwp.co2)
        ws_meta.cell(row=13, column=2, value=proj.gwp.ch4)
        ws_meta.cell(row=14, column=2, value=proj.gwp.n2o)
        ws_meta.cell(row=15, column=2, value=proj.gwp.ch4_fossil)
        ws_meta.cell(row=18, column=2, value="START")
        ws_meta.cell(row=18, column=3, value="WITH")
        ws_meta.cell(row=18, column=4, value="WITHOUT")

        # Additional Indicators headers
        ws_ai.cell(row=1, column=1, value="Activity and GHGs / Years")
        for i, year in enumerate(range(r.start_year, r.last_year)):
            ws_ai.cell(row=1, column=i + DATA_COL_START, value=year)

        # Inventory headers
        for col, header in enumerate(
            ["Activity", "Module", "IPCC Category", "Gas Type", "Value (tCO2-eq)"], 1
        ):
            ws_inv.cell(row=1, column=col, value=header).fill = _ORANGE

    def _write_conditionality_summary(self, wb: pxl.Workbook) -> None:
        """Balance split by NDC conditionality."""
        activities = self.result.activity_results
        if not any(ar.conditionality for ar in activities):
            return

        dur = self.result.duration
        groups = [("unconditional", "Unconditional"), ("conditional", "Conditional"), (None, "Not specified")]
        yearly = {key: [0.0] * dur for key, _ in groups}
        for ar in activities:
            key = ar.conditionality or None
            yearly[key] = list(map(sum, zip_longest(yearly[key], ar.total_emissions[:dur], fillvalue=0)))

        ws_res = wb[WS_RESULTS]
        row = ROW_NDC_FIRST
        for kind in ("Cumulative", "Yearly"):
            for key, label in groups:
                values = list(accumulate(yearly[key])) if kind == "Cumulative" else yearly[key]
                ws_res.cell(row=row, column=1, value=f"{label} - {kind.lower()} balance in Tco2-eq").fill = _ORANGE
                for i, v in enumerate(values):
                    ws_res.cell(row=row, column=i + DATA_COL_START, value=float(v))
                row += 1

    # -------------------------------------------------------------------------
    # Activity writing
    # -------------------------------------------------------------------------

    def _write_activity(self, wb: pxl.Workbook, ar: ActivityResult) -> None:
        ws_meta = wb[WS_METADATA]
        ws_ai = wb[WS_ADDITIONAL_INDICATORS]
        dur = self.result.duration

        # Metadata: activity title + T2 overrides
        meta_row = ws_meta.max_row + 1
        write_literal_cell(ws_meta, meta_row, 1, str(ar.title)).fill = _BLUE
        if ar.conditionality:
            meta_row += 1
            ws_meta.cell(row=meta_row, column=META_COL_LABEL, value="NDC conditionality")
            write_literal_cell(ws_meta, meta_row, META_COL_START, ar.conditionality.capitalize())
        for t2 in ar.t2_overrides:
            meta_row += 1
            write_literal_cell(ws_meta, meta_row, META_COL_LABEL, t2.label)
            write_literal_cell(ws_meta, meta_row, META_COL_TIER2, t2.value)

        # Additional Indicators: activity structure
        ai_base = ws_ai.max_row + 1
        write_literal_cell(ws_ai, ai_base, 1, str(ar.title)).fill = _ORANGE
        ws_ai.cell(row=ai_base + 1, column=1, value="Land Uses Targeted (ha)").fill = _BLUE
        ws_ai.cell(row=ai_base + 2, column=1, value="With project").fill = _BEIGE
        ws_ai.cell(row=ai_base + 3, column=1, value="Without project").fill = _BEIGE

        # with_row: the "With project" row – fixed, never moves
        # wo_row: the "Without project" row – shifts down as w rows are inserted
        with_row = ai_base + 2
        wo_row = ai_base + 3

        # Write modules
        for mr in ar.module_results:
            self._write_module_metadata(ws_meta, mr)

            # Additional Indicators: replicate original insert_rows logic.
            # w rows: always inserted right after "With project" (with_row is fixed).
            # Each insert shifts "Without project" and all existing wo data down by 1.
            for label, values in mr.additional_indicator_rows_w:
                ws_ai.insert_rows(with_row + 1)
                write_literal_cell(ws_ai, with_row + 1, 1, label)
                for i, v in enumerate(values[:dur]):
                    ws_ai.cell(with_row + 1, i + DATA_COL_START, v)
                wo_row += 1  # "Without project" shifted down

            # wo rows: always inserted right after "Without project" (wo_row).
            # wo_row stays fixed – wo data accumulates below it in reverse module order.
            for label, values in mr.additional_indicator_rows_wo:
                ws_ai.insert_rows(wo_row + 1)
                write_literal_cell(ws_ai, wo_row + 1, 1, label)
                for i, v in enumerate(values[:dur]):
                    ws_ai.cell(wo_row + 1, i + DATA_COL_START, v)
                # wo_row does NOT change: next insert also goes right after "Without project"

    def _write_results_sheet(
        self, ws: pxl.worksheet.worksheet.Worksheet, suffix: str, total_label: str
    ) -> list[int]:
        """Write the header and category rows and the activity/module blocks of a Results-shaped sheet.

        ``suffix`` selects the data: "" is the balance, "_w" / "_wo" are the
        absolute fluxes of the with / without scenario. One writer for all three
        keeps their layouts identical. Returns each module's title row, in report order.
        """
        r = self.result
        agg = r.aggregated
        dur = r.duration

        category_rows = [
            (ROW_FIRST_CATEGORY + offset, label, getattr(agg, attr + suffix))
            for offset, (label, attr) in enumerate(SUMMARY_CATEGORY_ROWS)
        ]
        yearly = list(map(sum, zip_longest(*(vals for _, _, vals in category_rows), fillvalue=0)))
        cumulative = list(accumulate(yearly))

        ws.cell(row=ROW_HEADER_YEARS, column=1, value="Activity and GHGs / Years")
        ws.cell(row=ROW_CUMULATIVE_BALANCE, column=1, value=f"Cumulative {total_label} in Tco2-eq")
        ws.cell(row=ROW_YEARLY_BALANCE, column=1, value=f"Yearly {total_label} in Tco2-eq")
        for row, label, _ in category_rows:
            ws.cell(row=row, column=1, value=label)

        for i, year in enumerate(range(r.start_year, r.last_year)):
            col = i + DATA_COL_START
            ws.cell(row=ROW_HEADER_YEARS, column=col, value=year)
            ws.cell(row=ROW_CUMULATIVE_BALANCE, column=col, value=cumulative[i])
            ws.cell(row=ROW_YEARLY_BALANCE, column=col, value=yearly[i])
            for row, _, vals in category_rows:
                ws.cell(row=row, column=col, value=vals[i])

        module_rows = []
        for ar in r.activity_results:
            activity_row = ws.max_row + 1
            write_literal_cell(ws, activity_row, 1, str(ar.title)).fill = _ORANGE
            for mr in ar.module_results:
                module_rows.append(self._write_module_results(ws, mr.title, getattr(mr, "result_rows" + suffix), dur))
            totals = getattr(ar, "total_emissions" + suffix)
            for i in range(dur):
                v = totals[i] if i < len(totals) else 0
                ws.cell(row=activity_row, column=i + DATA_COL_START, value=v).fill = _BEIGE
        return module_rows

    def _write_module_results(
        self, ws: pxl.worksheet.worksheet.Worksheet, title: str, rows: list[ResultRow], dur: int
    ) -> int:
        """Write a module's title row and result rows; returns the title row."""
        title_row = ws.max_row + 1
        write_literal_cell(ws, title_row, 1, str(title)).fill = _BLUE

        row = title_row
        for rr in rows:
            row += 1
            write_literal_cell(ws, row, 1, rr.label)
            vals = rr.yearly_values
            for i in range(dur):
                ws.cell(row=row, column=i + DATA_COL_START,
                        value=vals[i] if i < len(vals) else 0)
        return title_row

    def _write_module_metadata(
        self, ws_meta: pxl.worksheet.worksheet.Worksheet, mr: ModuleResult
    ) -> None:
        section_base = ws_meta.max_row + 1

        if mr.metadata_section_title:
            write_literal_cell(ws_meta, section_base, 1, mr.metadata_section_title).fill = _BLUE

        for mw in mr.metadata_writes:
            row = section_base + mw.row_offset
            cell = write_literal_cell(ws_meta, row, mw.col, mw.value)
            if mw.fill:
                cell.fill = _FILL_MAP.get(mw.fill, _BEIGE)

    # -------------------------------------------------------------------------
    # Balance-only summary (Results rows below the categories)
    # -------------------------------------------------------------------------

    def _write_results_summary(self, wb: pxl.Workbook) -> None:
        ws_res = wb[WS_RESULTS]
        agg = self.result.aggregated

        chf = self.result.cumulative_hectares_yearly
        hhf = self.result.cumulative_heads_yearly
        ctf = self.result.cumulative_catch_yearly
        for i, _year in enumerate(range(self.result.start_year, self.result.last_year)):
            col = i + DATA_COL_START
            hv = chf[i] if i < len(chf) else 0
            ws_res.cell(row=ROW_CUMULATIVE_HECTARES, column=col, value=hv).fill = _BEIGE
            hh = hhf[i] if i < len(hhf) else 0
            ws_res.cell(row=ROW_CUMULATIVE_HEADS, column=col, value=hh).fill = _BEIGE
            ct = ctf[i] if i < len(ctf) else 0
            ws_res.cell(row=ROW_CUMULATIVE_CATCH, column=col, value=ct).fill = _BEIGE
            ybw_wo = agg.yearly_balance_wo[i] if i < len(agg.yearly_balance_wo) else 0
            ws_res.cell(row=ROW_YEARLY_FLUX_WO, column=col, value=ybw_wo)
            ybw_w = agg.yearly_balance_w[i] if i < len(agg.yearly_balance_w) else 0
            ws_res.cell(row=ROW_YEARLY_FLUX_W, column=col, value=ybw_w)

    # -------------------------------------------------------------------------
    # Shadow Price of Carbon sheet
    # -------------------------------------------------------------------------

    def _write_shadow_price(self, wb: pxl.Workbook) -> None:
        ws = wb[WS_SHADOW_PRICE]

        # Row 1 header (4 cols merged look via empty cells with same fill)
        for col in range(1, 5):
            ws.cell(
                row=1, column=col,
                value="Economic value of GHG fluxes" if col == 1 else "",
            ).fill = _ORANGE

        ws.cell(row=2, column=1, value="Year")
        ws.cell(row=3, column=1, value="Without (tCO2-eq)")
        ws.cell(row=4, column=1, value="Low Boundary")
        ws.cell(row=5, column=1, value="High Boundary")
        ws.cell(row=7, column=1, value="")
        ws.cell(row=8, column=1, value="With (tCO2-eq)")
        ws.cell(row=9, column=1, value="Low Boundary")
        ws.cell(row=10, column=1, value="High Boundary")

        for i, spr in enumerate(self.result.shadow_price_rows):
            col = i + DATA_COL_START
            ws.cell(row=SPC_ROW_YEAR, column=col, value=spr.year)
            ws.cell(row=SPC_ROW_WO, column=col, value=spr.yearly_balance_wo)
            ws.cell(row=SPC_ROW_WITH, column=col, value=spr.yearly_balance_w)
            if spr.sp_wo_min is not None:
                ws.cell(row=SPC_ROW_WO_LOW, column=col, value=spr.sp_wo_min)
                ws.cell(row=SPC_ROW_WO_HIGH, column=col, value=spr.sp_wo_max)
                ws.cell(row=SPC_ROW_WITH_LOW, column=col, value=spr.sp_w_min)
                ws.cell(row=SPC_ROW_WITH_HIGH, column=col, value=spr.sp_w_max)

        # NPV section
        npv_start = SPC_NPV_START_ROW
        for col in range(1, 5):
            ws.cell(
                row=npv_start, column=col,
                value=(
                    "Present value of monetized absolute GHG emissions with SPC"
                    if col == 1 else ""
                ),
            ).fill = _ORANGE

        ws.cell(row=npv_start + 1, column=1, value="Insert rate of discounting")
        rate = 0.05
        rate_cell = ws.cell(row=npv_start + 1, column=3, value=rate)
        rate_cell.number_format = "0%"
        rate_ref = f"$C${npv_start + 1}"

        npv_year_row = npv_start + 3  # 15
        wo_tco2_row = npv_year_row + 1  # 16
        wo_low_row = npv_year_row + 2   # 17
        wo_high_row = npv_year_row + 3  # 18
        wo_sum_low_row = npv_year_row + 4   # 19
        wo_sum_high_row = npv_year_row + 5  # 20
        with_tco2_row = npv_year_row + 7   # 22
        with_low_row = npv_year_row + 8    # 23
        with_high_row = npv_year_row + 9   # 24
        with_sum_low_row = npv_year_row + 10   # 25
        with_sum_high_row = npv_year_row + 11  # 26

        ws.cell(row=npv_year_row, column=1, value="Year")
        ws.cell(row=wo_tco2_row, column=1, value="Without (tCO2-eq)")
        ws.cell(row=wo_low_row, column=1, value="Low Boundary $")
        ws.cell(row=wo_high_row, column=1, value="High Boundary $")
        ws.cell(row=wo_sum_low_row, column=1, value="Summed present value - low boundary ($)")
        ws.cell(row=wo_sum_high_row, column=1, value="Summed present value - high boundary ($)")
        ws.cell(row=with_tco2_row, column=1, value="With (tCO2-eq)")
        ws.cell(row=with_low_row, column=1, value="Low Boundary $")
        ws.cell(row=with_high_row, column=1, value="High Boundary $")
        ws.cell(row=with_sum_low_row, column=1, value="Summed present value - low boundary ($)")
        ws.cell(row=with_sum_high_row, column=1, value="Summed present value - high boundary ($)")

        # Undiscounted tCO2-eq rows: straight references to top section
        undiscounted_map = {
            SPC_ROW_WO: wo_tco2_row,
            SPC_ROW_WITH: with_tco2_row,
        }
        # Discounted monetized $ rows: negative discounted formula
        discounted_map = {
            SPC_ROW_WO_LOW: wo_low_row,
            SPC_ROW_WO_HIGH: wo_high_row,
            SPC_ROW_WITH_LOW: with_low_row,
            SPC_ROW_WITH_HIGH: with_high_row,
        }

        def number(row: int, col: int) -> float:
            return ws.cell(row=row, column=col).value or 0  # a blank cell counts as 0 in an Excel formula

        present_value_sums = dict.fromkeys(discounted_map.values(), 0.0)
        num_years = self.result.last_year - self.result.start_year
        for i in range(num_years):
            col = i + DATA_COL_START
            col_letter = get_column_letter(col)
            year = number(SPC_ROW_YEAR, col)
            write_formula_cell(ws, npv_year_row, col, f"={col_letter}2", year)
            for spc_row, npv_row in undiscounted_map.items():
                write_formula_cell(ws, npv_row, col, f"={col_letter}{spc_row}", number(spc_row, col))
            for spc_row, npv_row in discounted_map.items():
                present_value = -number(spc_row, col) / (1 + rate) ** (year - number(SPC_ROW_YEAR, DATA_COL_START))
                present_value_sums[npv_row] += present_value
                write_formula_cell(
                    ws, npv_row, col,
                    f"=-{col_letter}{spc_row}/(1+{rate_ref})^({col_letter}$2-$B$2)", present_value,
                )

        # Summed present value rows (column B only)
        if num_years > 0:
            last_col_letter = get_column_letter(DATA_COL_START + num_years - 1)
            for sum_row, npv_row in (
                (wo_sum_low_row, wo_low_row),
                (wo_sum_high_row, wo_high_row),
                (with_sum_low_row, with_low_row),
                (with_sum_high_row, with_high_row),
            ):
                write_formula_cell(
                    ws, sum_row, DATA_COL_START,
                    f"=SUM(B{npv_row}:{last_col_letter}{npv_row})", present_value_sums[npv_row],
                )

        # Nominal SPC table
        ws.cell(
            row=SPC_NOMINAL_ROW, column=1,
            value=f"Shadow Price of Carbon, nominal ({self.result.spc_usd_year} $US) - World Bank*",
        ).fill = _ORANGE
        for col in range(2, 8):
            ws.cell(row=SPC_NOMINAL_ROW, column=col, value="").fill = _ORANGE
        ws.cell(row=SPC_NOMINAL_ROW + 1, column=1, value="Year")
        ws.cell(row=SPC_NOMINAL_ROW + 2, column=1, value=f"Low {self.result.spc_usd_year}")
        ws.cell(row=SPC_NOMINAL_ROW + 3, column=1, value="High")

        nominal = self.result.nominal_shadow_prices
        extra = self.result.extra_shadow_prices
        for i, sp in enumerate(nominal + extra):
            col = i + DATA_COL_START
            ws.cell(row=SPC_NOMINAL_ROW + 1, column=col, value=sp.year)
            ws.cell(row=SPC_NOMINAL_ROW + 2, column=col, value=round(sp.min_value, 2))
            ws.cell(row=SPC_NOMINAL_ROW + 3, column=col, value=round(sp.max_value, 2))
            if i >= len(nominal):
                ws.cell(row=SPC_NOMINAL_ROW + 1, column=col).fill = _RED
                ws.cell(row=SPC_NOMINAL_ROW + 2, column=col).fill = _RED
                ws.cell(row=SPC_NOMINAL_ROW + 3, column=col).fill = _RED

        ws.cell(
            row=SPC_NOMINAL_ROW + 5, column=1,
            value=(
                "* The shadow price of carbon (SPC) beyond 2050 is calculated by applying a 2.25% "
                "annual increase in the SPC values starting from 2050, as per World Bank (2024), "
                "2024 Guidance Note on Shadow Price of Carbon in Economic Analysis, "
                "Washington, D.C.: World Bank Group."
            ),
        )

    # -------------------------------------------------------------------------
    # Inventory sheet
    # -------------------------------------------------------------------------

    def _write_inventory(self, wb: pxl.Workbook) -> None:
        ws_inv = wb[WS_INVENTORY]
        items = self.result.inventory_items

        if not items:
            ws_inv.cell(
                row=2, column=1,
                value="No inventory data available for this project.",
            ).fill = _BEIGE
            return

        for i, item in enumerate(items, start=2):
            write_literal_cell(ws_inv, i, INV_COL_ACTIVITY, item.activity_name)
            write_literal_cell(ws_inv, i, INV_COL_MODULE, item.module_name)
            write_literal_cell(ws_inv, i, INV_COL_IPCC_CATEGORY, item.ipcc_category)
            write_literal_cell(ws_inv, i, INV_COL_GAS_TYPE, item.gas_type)
            ws_inv.cell(row=i, column=INV_COL_VALUE, value=item.value)

    def _write_indicators(self, wb: pxl.Workbook) -> None:
        data = self.result.indicators
        if not data:
            return
        ws = wb.create_sheet(WS_INDICATORS)
        row = 1
        for group in data["groups"]:
            write_literal_cell(ws, row, 1, str(group["label"])).fill = _BLUE
            row += 1
            if not group["available"]:
                ws.cell(row=row, column=1, value="Not applicable to this project").fill = _BEIGE
                row += 2
                continue
            # Scenario indicators and single-value ones (such as FLW reductions) get a table each, so no
            # column is left empty.
            single = [item for item in group["indicators"] if item["with"] is None and item["without"] is None]
            paired = [item for item in group["indicators"] if item not in single]
            tables = (
                (["Indicator", "Unit", "With project", "Without project"], paired, ("with", "without")),
                (["Indicator", "Unit", "Value"], single, ("value",)),
            )
            for headers, items, keys in tables:
                if not items:
                    continue
                if items is single and paired:
                    row += 1
                for col, header in enumerate(headers, start=1):
                    ws.cell(row=row, column=col, value=header)
                row += 1
                for item in items:
                    for col, value in enumerate([str(item["label"]), item["unit"], *(item[k] for k in keys)], start=1):
                        write_literal_cell(ws, row, col, value)
                    row += 1
            series_rows = [item for item in group["indicators"] if item.get("series")]
            for item in series_rows:
                row += 1
                series = item["series"]
                write_literal_cell(ws, row, 1, f"{item['label']} ({item['unit']})").fill = _ORANGE
                for i, year in enumerate(series["years"]):
                    ws.cell(row=row, column=i + DATA_COL_START, value=year)
                for label, key in (("With project", "with"), ("Without project", "without")):
                    row += 1
                    ws.cell(row=row, column=1, value=label)
                    for i, value in enumerate(series[key]):
                        ws.cell(row=row, column=i + DATA_COL_START, value=value)
                row += 1
            matrix = (group.get("data") or {}) if group["id"] == "land_use_change_matrix" else {}
            for label, key in (("With project (ha), from row to column", "with"), ("Without project (ha), from row to column", "without")):
                if key not in matrix:
                    continue
                row += 1
                ws.cell(row=row, column=1, value=label).fill = _ORANGE
                for j, category in enumerate(matrix["categories"]):
                    write_literal_cell(ws, row, j + DATA_COL_START, str(category["label"]))
                for i, category in enumerate(matrix["categories"]):
                    row += 1
                    write_literal_cell(ws, row, 1, str(category["label"]))
                    for j, value in enumerate(matrix[key][i]):
                        cell = ws.cell(row=row, column=j + DATA_COL_START, value=value)
                        if i == j:  # land that keeps its use, shaded as in the app
                            cell.fill = _BEIGE
                row += 1
            row += 1
