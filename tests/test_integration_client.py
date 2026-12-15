"""Opt-in integration tests targeting a live local Kinaxis Maestro instance.

Run explicitly when a local Maestro instance is available and configured via
environment variables or a local git-ignored ``.env`` file (see ``.env.example``):

    uv run pytest -m integration -v
"""

from __future__ import annotations

import pytest

from maestro.client import MaestroClient
from maestro.exceptions import MaestroAuthError, MaestroHTTPError
from maestro.models import normalize_handle_id

pytestmark = pytest.mark.integration


def test_live_maestro_auth_and_connectivity(live_maestro_client: MaestroClient) -> None:
    """Verify configured credentials authenticate and perform a read-only probe."""
    # Verify auth acquisition (e.g. live /oauth2/token handshake when using OAuth2).
    live_maestro_client.authenticate()

    # Non-destructive read-only probe against Mfg::Part (1 field, 1-row page + finishExport=true).
    try:
        export_meta = live_maestro_client.post_json(
            live_maestro_client.bulk_export_url,
            json_body={
                "Scenario": live_maestro_client.default_scenario.to_api_dict(),
                "Table": {"Namespace": "Mfg", "Name": "Part"},
                "Fields": ["Name"],
                "Filter": "",
            },
        )
    except MaestroAuthError as exc:
        pytest.fail(f"Authentication against local Maestro instance failed: {exc}")
    except MaestroHTTPError as exc:
        pytest.fail(
            f"Unexpected HTTP failure against local Maestro instance: {exc} "
            f"| body={exc.response_excerpt!r}"
        )

    assert "ExportId" in export_meta
    assert "TotalRows" in export_meta
    assert isinstance(export_meta["TotalRows"], int)

    # Fetch 1 row and immediately finish the export so no server-side handle is left open.
    export_id = normalize_handle_id(str(export_meta["ExportId"]))
    page = live_maestro_client.get_json(
        f"{live_maestro_client.bulk_export_url}/{export_id}",
        params={
            "startRow": 0,
            "pageSize": 1,
            "delimiter": "\t",
            "finishExport": "true",
        },
    )
    assert "Rows" in page
    assert isinstance(page["Rows"], list)
    assert len(page["Rows"]) <= 1
