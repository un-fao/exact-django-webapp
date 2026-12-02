"""ExcelFileManager – handles in-memory Excel workbook lifecycle."""

from __future__ import annotations

import math
import os
import re
import tempfile
import zipfile
from datetime import datetime
from io import BytesIO
from typing import Any

from django.utils.functional import Promise
import openpyxl as pxl
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell
from openpyxl.worksheet.worksheet import Worksheet


def write_literal_cell(ws: Worksheet, row: int, column: int, value: Any) -> Cell:
    """Write ``value`` like ``ws.cell(row, column, value)``, but keep strings as literal text.

    openpyxl turns a string starting with "=" into a formula (and "#N/A"-style strings into
    error cells), so user text such as ``=HYPERLINK(...)`` would run in the reader's Excel.
    Control characters are dropped because openpyxl refuses them and would abort the report.
    openpyxl already truncates strings to Excel's 32,767-character cell limit.
    Lazy translations are rendered to text first. Other non-string values are written unchanged.
    """
    if isinstance(value, Promise):
        value = str(value)
    if not isinstance(value, str):
        return ws.cell(row=row, column=column, value=value)
    cell = ws.cell(row=row, column=column, value=ILLEGAL_CHARACTERS_RE.sub("", value))
    cell.data_type = "s"
    return cell


# A formula cell as openpyxl saves it, with an empty result (the spelling depends on whether lxml is installed).
_FORMULA_WITHOUT_RESULT = re.compile(r'(<c r="([A-Z]+[0-9]+)"[^>]*><f>[^<]*</f>)<v\s*(?:/>|></v>)')


def write_formula_cell(ws: Worksheet, row: int, column: int, formula: str, result: float) -> Cell:
    """Write ``formula`` and remember its ``result``, which ``ExcelFileManager.finalize`` stores in the file.

    Excel shows the stored result where it does not calculate (Protected View, previews) and recalculates elsewhere.
    """
    cell = ws.cell(row=row, column=column, value=formula)
    # NaN and infinity are not valid cell values, and would make Excel report the file as corrupt.
    if math.isfinite(result):
        vars(ws).setdefault("formula_results", {})[cell.coordinate] = float(result)
    return cell


def _store_formula_results(data: bytes, workbook: pxl.Workbook) -> bytes:
    """Fill in the formula results, which openpyxl cannot save next to a formula."""
    results_by_path = {ws.path.lstrip("/"): getattr(ws, "formula_results", {}) for ws in workbook.worksheets}
    out = BytesIO()
    with zipfile.ZipFile(BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            content = source.read(item)
            results = results_by_path.get(item.filename)
            if results:
                content = _FORMULA_WITHOUT_RESULT.sub(
                    lambda m: f"{m[1]}<v>{results[m[2]]!r}</v>" if m[2] in results else m[0], content.decode()
                ).encode()
            target.writestr(item, content)
    return out.getvalue()


class ExcelFileManager:
    def __init__(self):
        self._workbook: pxl.Workbook = self._create_initial_workbook()

    def _create_initial_workbook(self) -> pxl.Workbook:
        """Create the skeleton openpyxl workbook with required worksheets."""
        wb = pxl.Workbook()
        wb.active.title = "Results"
        wb.create_sheet("Results - With")
        wb.create_sheet("Results - Without")
        wb.create_sheet("Metadata")
        ai_ws = wb.create_sheet("Additional Indicators")
        wb.create_sheet("Shadow Price of Carbon")
        wb.create_sheet("Inventory")
        ai_ws.sheet_state = "hidden"
        return wb

    def get_workbook(self) -> pxl.Workbook:
        """Return the live in-memory workbook (no serialization/deserialization)."""
        return self._workbook

    def save_workbook(self, workbook: pxl.Workbook) -> None:
        """No-op: workbook is kept in memory; call finalize() once at the end."""
        # Keep the reference in sync in case the caller passes it back
        self._workbook = workbook

    def finalize(self) -> bytes:
        """Serialize the workbook to bytes and optionally save to disk."""
        buf = BytesIO()
        self._workbook.save(buf)
        data = _store_formula_results(buf.getvalue(), self._workbook)

        if os.environ.get("EXACT_SAVE_REPORTS_TO_FILE"):
            reports_dir = os.path.join(tempfile.gettempdir(), "reports")
            os.makedirs(reports_dir, exist_ok=True)
            filename = f"{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.xlsx"
            filepath = os.path.join(reports_dir, filename)
            with open(filepath, "wb") as f:
                f.write(data)
            self.saved_report_path = filepath

        return data

    def get_excel_bytes(self) -> bytes:
        """Serialize and return the workbook as bytes."""
        return self.finalize()
