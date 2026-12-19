"""Opt-in live integration tests for DataTable bulk export against local Maestro."""

from __future__ import annotations

import pytest

from maestro.client import MaestroClient
from maestro.data_model import DataModel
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
