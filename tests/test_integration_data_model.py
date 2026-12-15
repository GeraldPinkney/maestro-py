"""Opt-in integration tests for DataModel.from_workbook() against a live Maestro instance."""

from __future__ import annotations

import os

import pytest

from maestro.client import MaestroClient
from maestro.data_model import DataModel
from maestro.exceptions import MaestroHTTPError, MaestroModelError

pytestmark = pytest.mark.integration


def test_live_data_model_from_helper_workbook(live_maestro_client: MaestroClient) -> None:
    """Verify DataModel.from_workbook() against the live local Maestro helper workbook."""
    workbook_name = os.environ.get("MAESTRO_HELPER_WORKBOOK", "KXSHelperREST").strip()
    try:
        dm = DataModel.from_workbook(live_maestro_client, workbook=workbook_name)
    except (MaestroHTTPError, MaestroModelError) as exc:
        if "404" in str(exc) or "not exist" in str(exc).lower():
            pytest.skip(f"Helper workbook {workbook_name!r} not uploaded in local Maestro: {exc}")
        raise

    assert len(dm) > 0
    assert "Mfg::Part" in dm
    part = dm.get_table("Mfg::Part")
    assert part.is_keyed is True
    assert dm.validate_field("Mfg::Part", "Name") is True
    assert dm.validate_field("Mfg::Part", "Site.Value") is True
