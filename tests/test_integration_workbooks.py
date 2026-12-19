"""Opt-in live integration tests for Workbook and Worksheet against local Maestro."""

from __future__ import annotations

import os

import pytest

from maestro.client import MaestroClient
from maestro.exceptions import MaestroHTTPError
from maestro.workbooks import Workbook

pytestmark = pytest.mark.integration


def test_live_workbook_and_worksheet_refresh(live_maestro_client: MaestroClient) -> None:
    """Verify multi-worksheet Workbook.refresh() against local Maestro KXSHelperREST."""
    workbook_name = os.environ.get("MAESTRO_HELPER_WORKBOOK", "KXSHelperREST").strip()
    wb = Workbook(
        live_maestro_client,
        workbook_name,
        worksheet_names=["DataModel_Tables", "DataModel_Fields"],
        variable_values={
            "DataModel_IsHidden": "No",
            "DataModel_IsReadOnly": "All",
            "DataModel_IsIncludeDataTypeSet": "N",
            "FilterType": "All",
        },
    )

    try:
        refreshed = wb.refresh(page_size=2000)
    except MaestroHTTPError as exc:
        if exc.status_code == 404:
            pytest.skip(f"Helper workbook {workbook_name!r} not uploaded in local Maestro: {exc}")
        raise

    assert set(refreshed.keys()) == {"DataModel_Tables", "DataModel_Fields"}
    tables_ws = wb["DataModel_Tables"]
    fields_ws = wb["DataModel_Fields"]
    assert len(tables_ws) > 0
    assert len(fields_ws) > 0
    assert len(tables_ws.columns) >= 4
    assert tables_ws[0].to_dict()["Name"]
    assert len(tables_ws[0].cells()) == len(tables_ws.columns)
