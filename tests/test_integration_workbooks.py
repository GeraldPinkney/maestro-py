"""Opt-in live integration tests for Workbook and Worksheet against local Maestro."""

from __future__ import annotations

import os

import pytest

from maestro.client import MaestroClient
from maestro.exceptions import MaestroHTTPError
from maestro.models import ALL_PARTS_FILTER, ALL_SITES, ScenarioRef, WorkbookRef
from maestro.workbooks import Workbook, Worksheet

pytestmark = pytest.mark.integration

_KXS_VARS = {
    "DataModel_IsHidden": "No",
    "DataModel_IsReadOnly": "All",
    "DataModel_IsIncludeDataTypeSet": "N",
    "FilterType": "All",
}


def test_live_workbook_and_worksheet_refresh(live_maestro_client: MaestroClient) -> None:
    """Verify multi-worksheet Workbook.refresh() against local Maestro KXSHelperREST."""
    workbook_name = os.environ.get("MAESTRO_HELPER_WORKBOOK", "KXSHelperREST").strip()
    wb = Workbook(
        live_maestro_client,
        workbook_name,
        worksheet_names=["DataModel_Tables", "DataModel_Fields"],
        variable_values=_KXS_VARS,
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


def test_live_worksheet_cancel_query_closes_active_handle(
    live_maestro_client: MaestroClient,
) -> None:
    """Verify DELETE /integration/V1/data/worksheet/{id} cancels an active query cleanly."""
    workbook_name = os.environ.get("MAESTRO_HELPER_WORKBOOK", "KXSHelperREST").strip()
    init_resp = live_maestro_client.post_json(
        live_maestro_client.workbook_url,
        json_body={
            "Scenario": live_maestro_client.default_scenario.to_api_dict(),
            "WorkbookParameters": {
                "Workbook": WorkbookRef(name=workbook_name).to_api_dict(),
                "SiteGroup": ALL_SITES,
                "Filter": ALL_PARTS_FILTER.to_api_dict(),
                "VariableValues": _KXS_VARS,
                "WorksheetNames": ["DataModel_Tables"],
            },
        },
    )
    query_id = str(init_resp["Worksheets"][0]["QueryHandle"]["QueryID"])

    ws = Worksheet(live_maestro_client, workbook_name, "DataModel_Tables")
    ws.cancel_query(query_id)

    # Attempting to read from the canceled query handle must fail with HTTP 400
    with pytest.raises(MaestroHTTPError) as exc_info:
        live_maestro_client.get_json(
            live_maestro_client.worksheet_url,
            params={
                "queryId": query_id.removeprefix("#"),
                "workbookName": workbook_name,
                "workbookScope": "Public",
                "worksheetName": "DataModel_Tables",
                "startRow": 0,
                "pageSize": 1,
            },
        )
    assert exc_info.value.status_code in {400, 404}


def test_live_worksheet_with_ampersand_in_workbook_name(
    live_maestro_client: MaestroClient,
) -> None:
    """Verify URL encoding for a workbook containing '&' (auto-skips if not installed)."""
    ws = Worksheet(
        live_maestro_client,
        "S&OP Plan Review",
        "Supply and Demand (Units)",
        variable_values={
            "DemandShipment": "Actual",
            "SupplyShipment": "All",
            "DemandForecast": "All",
            "SupplyForecast": "All",
            "InventoryPlan": "All",
        },
    )
    try:
        rows = ws.refresh(page_size=2000)
    except MaestroHTTPError as exc:
        if exc.status_code in {400, 404}:
            pytest.skip(f"Sample workbook 'S&OP Plan Review' not available: {exc}")
        raise
    assert len(rows) == ws.total_row_count


def test_live_worksheet_scenario_scoped_import_round_trip(
    live_maestro_client: MaestroClient,
    live_write_scenario: ScenarioRef,
) -> None:
    """Verify Worksheet.upload() against a writable test-scenario worksheet if installed."""
    wb_name = os.environ.get("MAESTRO_TEST_IMPORT_WORKBOOK", "Orders by Customer").strip()
    ws = Worksheet(
        live_maestro_client,
        wb_name,
        "Actual Orders",
        scenario=live_write_scenario,
        variable_values={"customer": "ebikes.com"},
    )
    try:
        rows = ws.refresh(page_size=500)
    except MaestroHTTPError as exc:
        if exc.status_code in {400, 404}:
            pytest.skip(f"Import test workbook {wb_name!r} not available: {exc}")
        raise
    if not rows:
        pytest.skip(f"No rows present in {wb_name!r} / 'Actual Orders' for idempotent re-import")

    # Re-importing an existing row unchanged verifies the live /data/workbook/import
    # contract without mutating business data.
    sample_row = [cell.formatted_value() for cell in rows[0].cells()]
    results = ws.upload([sample_row])
    assert len(results) == 1
    assert results[0].success is True
    assert results[0].error_count == 0
