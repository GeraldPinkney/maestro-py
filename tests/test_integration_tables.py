"""Opt-in live integration tests for DataTable bulk export, upload, and delete."""

from __future__ import annotations

import uuid

import pytest

from maestro.client import MaestroClient
from maestro.data_model import DataModel
from maestro.models import ScenarioRef
from maestro.tables import DataTable

pytestmark = pytest.mark.integration


def test_live_datatable_multipage_concurrent_export_and_repeat_refresh(
    live_maestro_client: MaestroClient,
) -> None:
    """Verify multi-page concurrent bulk export of Mfg::Part and repeat refresh."""
    dm = DataModel.from_package()
    parts = DataTable(
        live_maestro_client,
        dm,
        "Mfg::Part",
        columns=["Name", "Site.Value", "Description"],
    )

    # Use page_size=2000 to exercise multi-page concurrent fetching + final finishExport=true
    rows = parts.refresh(page_size=2000)
    assert len(rows) > 0
    assert len(parts) == len(rows)
    assert parts.total_row_count == len(rows)
    assert parts[0].Name
    assert parts[0].Site_Value
    assert set(parts[0].to_dict().keys()) == {"Name", "Site.Value", "Description"}

    # Calling refresh() a second time on the same DataTable must succeed cleanly
    rows_again = parts.refresh(page_size=2000)
    assert len(rows_again) == len(rows)
    assert parts.refresh_count == 2


def test_live_datatable_zero_row_filtered_export(
    live_maestro_client: MaestroClient,
) -> None:
    """Verify TotalRows == 0 filtered export returns [] without hitting HTTP 404."""
    dm = DataModel.from_package()
    parts = DataTable(
        live_maestro_client,
        dm,
        "Mfg::Part",
        columns=["Name", "Site.Value"],
        table_filter='Name = "__MAESTRO_PY_NONEXISTENT_PART__"',
    )

    rows = parts.refresh()
    assert rows == []
    assert len(parts) == 0
    assert bool(parts) is False
    assert parts.total_row_count == 0


def test_live_datatable_nested_reference_columns_export(
    live_maestro_client: MaestroClient,
) -> None:
    """Verify nested reference column explosion works against live Mfg::IndependentDemand."""
    dm = DataModel.from_package()
    demand = DataTable(
        live_maestro_client,
        dm,
        "Mfg::IndependentDemand",
        columns=[
            "Order.Id",
            "Order.Site",
            "Order.Type.ControlSet.Value",
            "Order.Type",
            "Line",
            "Part.Name",
            "Part.Site",
            "DueDate",
            "Quantity",
        ],
    )
    rows = demand.refresh(page_size=5000)
    assert len(rows) == demand.total_row_count
    assert "Order.Site.Value" in [c.name for c in demand.columns]
    assert "Part.Site.Value" in [c.name for c in demand.columns]


def test_live_datatable_scenario_scoped_insert_update_delete_round_trip(
    live_maestro_client: MaestroClient,
    live_write_scenario: ScenarioRef,
) -> None:
    """Insert, verify, update, and delete a synthetic Mfg::PlannerCode row in a test scenario."""
    dm = DataModel.from_package()

    # Look up one non-empty Site.Value from the target scenario to avoid hardcoding demo data
    probe = DataTable(
        live_maestro_client,
        dm,
        "Core::Site",
        columns=["Value"],
        scenario=live_write_scenario,
    )
    site_rows = probe.refresh(page_size=500)
    site_value = next((row.Value for row in site_rows if row.Value), None)
    if site_value is None:
        pytest.skip(f"No non-empty Core::Site rows found in scenario {live_write_scenario.name!r}")

    code_value = f"MPY_{uuid.uuid4().hex[:8].upper()}"
    planners = DataTable(
        live_maestro_client,
        dm,
        "Mfg::PlannerCode",
        columns=["Value", "Site.Value", "Description"],
        table_filter=f'Value = "{code_value}"',
        scenario=live_write_scenario,
    )

    inserted_row = [code_value, site_value, "maestro-py live rw initial"]
    updated_row = [code_value, site_value, "maestro-py live rw updated"]

    try:
        # 1. Insert via bulk upload
        insert_results = planners.upload([inserted_row])
        assert len(insert_results) == 1
        assert insert_results[0].is_success is True
        assert insert_results[0].inserted >= 1

        # 2. Read back and verify inserted row
        after_insert = planners.refresh()
        assert len(after_insert) == 1
        assert after_insert[0].Value == code_value
        assert after_insert[0].Site_Value == site_value
        assert after_insert[0].Description == "maestro-py live rw initial"

        # 3. Update via bulk upload and verify modified value
        update_results = planners.upload([updated_row])
        assert len(update_results) == 1
        assert update_results[0].is_success is True
        assert update_results[0].modified >= 1

        after_update = planners.refresh()
        assert len(after_update) == 1
        assert after_update[0].Description == "maestro-py live rw updated"
    finally:
        # 4. Always delete synthetic test row so the scenario stays clean
        del_results = planners.delete([updated_row])
        assert len(del_results) == 1
        assert del_results[0].is_success is True

    # 5. Confirm zero rows remain for the synthetic test planner code
    after_delete = planners.refresh()
    assert after_delete == []
