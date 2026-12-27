"""Unit tests for AsyncMaestroClient, async OAuth2 lock safety, and async operations."""

from __future__ import annotations

import asyncio
import json
import pathlib

import httpx
import pytest

from maestro.auth import BasicAuth, OAuth2ClientCredentialsAuth
from maestro.client import MaestroConfig
from maestro.data_model import DataModel
from maestro.exceptions import MaestroAuthError, MaestroConfigError, MaestroScriptError
from maestro.models import ScenarioRef, ScriptResult


def _make_data_model(tmp_path: pathlib.Path) -> DataModel:
    tables_tsv = "Table\tNamespace\tType\tKeyed\tIdentification Fields\nPart\tMfg\tInput\tY\tName\n"
    fields_tsv = (
        "Table\tNamespace\tField\tFieldNameSpace\tKey\tType\treferencedTable\t"
        "Related Namespace\tCorresponding Field\tCorresponding Namespace\n"
        "Part\tMfg\tName\tMfg\tY\tString\t\t\t\t\n"
        "Part\tMfg\tDescription\tCustom\tN\tString\t\t\t\t\n"
    )
    (tmp_path / "Tables.tab").write_text(tables_tsv, encoding="utf-8")
    (tmp_path / "Fields.tab").write_text(fields_tsv, encoding="utf-8")
    return DataModel.from_directory(tmp_path)


def test_async_client_lifecycle_oauth2_lock_401_refresh_and_retries() -> None:
    """Issue #48: AsyncMaestroClient closes cleanly, coalesces OAuth2 refreshes, and retries."""
    from maestro import AsyncMaestroClient

    token_calls = 0
    api_calls = 0
    expired_once = False

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls, api_calls, expired_once
        if str(request.url).endswith("/oauth2/token"):
            token_calls += 1
            await asyncio.sleep(0)
            return httpx.Response(
                200,
                json={"access_token": f"tok-{token_calls}", "expires_in": 3600},
            )
        api_calls += 1
        auth_hdr = request.headers.get("Authorization", "")
        if not expired_once and auth_hdr == "Bearer tok-1":
            expired_once = True
            return httpx.Response(401, text="expired")
        if api_calls == 4:
            return httpx.Response(429, headers={"Retry-After": "1"}, text="rate limited")
        return httpx.Response(200, json={"ok": True, "auth": auth_hdr})

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async def _run() -> None:
        auth = OAuth2ClientCredentialsAuth(
            client_id="cid",
            client_secret="super-secret",
            token_url="https://maestro.example.com/oauth2/token",
        )
        cfg = MaestroConfig(
            base_url="https://maestro.example.com",
            auth=auth,
            max_retries=2,
        )
        async with AsyncMaestroClient(
            cfg,
            transport=httpx.MockTransport(handler),
            sleep=fake_sleep,
        ) as client:
            assert client.is_closed is False
            # Concurrent requests coalesce onto a single initial OAuth2 token call
            r1, r2 = await asyncio.gather(
                client.get_json(f"{client.base_url}/ping"),
                client.get_json(f"{client.base_url}/ping"),
            )
            assert r1["ok"] is True
            assert r2["ok"] is True
            # Trigger 429 retry
            r3 = await client.get_json(f"{client.base_url}/ping")
            assert r3["ok"] is True

        assert client.is_closed is True
        with pytest.raises(MaestroConfigError, match="closed"):
            await client.get_json(f"{client.base_url}/ping")

    asyncio.run(_run())
    assert token_calls == 2  # 1 initial coalesced + 1 after 401 refresh
    assert sleeps == [1.0]


def test_async_client_core_operations_scripts_bulk_and_workbooks(
    tmp_path: pathlib.Path,
) -> None:
    """Issue #48: async run_script, export_table, upload/delete, and worksheet/workbook refresh."""
    from maestro import AsyncMaestroClient

    dm = _make_data_model(tmp_path)
    export_gets: list[tuple[str, str]] = []
    ws_gets: list[tuple[str, str]] = []
    bulk_calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        # Script
        if "/integration/V1/script/" in url:
            if url.endswith("/FailScript"):
                return httpx.Response(
                    200,
                    json={"ScriptError": {"Code": "Err", "Message": "Boom"}},
                )
            return httpx.Response(200, json={"Console": "hi", "Value": 7})

        # Bulk export
        if url.endswith("/integration/V1/bulk/export"):
            body = json.loads(request.read().decode("utf-8"))
            assert body["Fields"] == ["Name", "Custom::Description"]
            return httpx.Response(200, json={"ExportId": "#ae_1", "TotalRows": 3})
        if "/integration/V1/bulk/export/ae_1" in url:
            start = request.url.params["startRow"]
            finish = request.url.params["finishExport"]
            export_gets.append((start, finish))
            if start == "0":
                return httpx.Response(200, json={"Rows": ["P1\tD1", "P2\tD2"]})
            return httpx.Response(200, json={"Rows": ["P3\tD3"]})

        # Bulk upload / remove
        if url.endswith("/integration/V1/bulk/upload"):
            bulk_calls.append("upload_init")
            return httpx.Response(200, json={"UploadId": "#au_1"})
        if url.endswith("/integration/V1/bulk/upload/au_1/complete"):
            bulk_calls.append("upload_complete")
            return httpx.Response(
                200,
                json={"Results": {"Status": "Success", "InsertedRowCount": 1, "ErrorRowCount": 0}},
            )
        if url.endswith("/integration/V1/bulk/remove"):
            bulk_calls.append("remove_init")
            return httpx.Response(200, json={"RemovalId": "#ar_1"})
        if url.endswith("/integration/V1/bulk/remove/ar_1/complete"):
            bulk_calls.append("remove_complete")
            return httpx.Response(
                200,
                json={"Results": {"Status": "Success", "DeleteRowCount": 1, "ErrorRowCount": 0}},
            )

        # Workbook / Worksheet
        if url.endswith("/integration/V1/data/workbook"):
            body = json.loads(request.read().decode("utf-8"))
            ws_name = body["WorkbookParameters"]["WorksheetNames"][0]
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": ws_name,
                            "QueryHandle": {"QueryID": f"#q_{ws_name}"},
                            "TotalRowCount": 2,
                            "Columns": [{"Id": "Part", "Name": "Part", "DataType": "String"}],
                        }
                    ]
                },
            )
        if "/integration/V1/data/worksheet" in url:
            ws_name = request.url.params["worksheetName"]
            start = request.url.params["startRow"]
            ws_gets.append((ws_name, start))
            return httpx.Response(200, json={"Rows": [{"Values": [f"{ws_name}-{start}"]}]})

        return httpx.Response(404)

    async def _run() -> None:
        cfg = MaestroConfig(
            base_url="https://maestro.example.com",
            auth=BasicAuth("ws_user", "secret-pw"),
        )
        async with AsyncMaestroClient(cfg, transport=httpx.MockTransport(handler)) as client:
            script_res = await client.run_script("OkScript", parameters={"a": 1})
            assert script_res == ScriptResult(console="hi", value=7, status="Success")

            with pytest.raises(MaestroScriptError, match="Boom"):
                await client.run_script("FailScript")

            rows = await client.export_table(
                dm,
                "Mfg::Part",
                columns=["Name", "Description"],
                page_size=2,
            )
            assert [r.to_dict() for r in rows] == [
                {"Name": "P1", "Description": "D1"},
                {"Name": "P2", "Description": "D2"},
                {"Name": "P3", "Description": "D3"},
            ]

            up_res = await client.upload_table(
                dm,
                "Mfg::Part",
                [["P1", "D1"]],
                columns=["Name", "Description"],
                scenario=ScenarioRef("Sandbox", "Public"),
            )
            assert up_res[0].inserted == 1

            del_res = await client.delete_table_rows(
                dm,
                "Mfg::Part",
                [["P1", "D1"]],
                columns=["Name", "Description"],
            )
            assert del_res[0].deleted == 1

            ws_rows = await client.refresh_worksheet("Orders", "SheetA", page_size=1)
            assert [r.to_dict() for r in ws_rows] == [{"Part": "SheetA-0"}, {"Part": "SheetA-1"}]

            wb_data = await client.refresh_workbook("Orders", ["Sheet1", "Sheet2"], page_size=1)
            assert set(wb_data) == {"Sheet1", "Sheet2"}
            assert [r["Part"] for r in wb_data["Sheet1"]] == ["Sheet1-0", "Sheet1-1"]
            assert [r["Part"] for r in wb_data["Sheet2"]] == ["Sheet2-0", "Sheet2-1"]

    asyncio.run(_run())
    assert export_gets == [("0", "false"), ("2", "true")]
    assert bulk_calls == ["upload_init", "upload_complete", "remove_init", "remove_complete"]
    # Per-worksheet pages must be strictly ascending (0 before 1)
    for sheet in ("SheetA", "Sheet1", "Sheet2"):
        sheet_offsets = [start for name, start in ws_gets if name == sheet]
        assert sheet_offsets == ["0", "1"]


def test_async_client_propagates_auth_error_without_leaking_secrets() -> None:
    from maestro import AsyncMaestroClient

    async def _run() -> None:
        cfg = MaestroConfig(
            base_url="https://maestro.example.com",
            auth=BasicAuth("ws_user", "top-secret-pw"),
        )
        async with AsyncMaestroClient(
            cfg,
            transport=httpx.MockTransport(lambda _req: httpx.Response(403, text="forbidden")),
        ) as client:
            with pytest.raises(MaestroAuthError) as exc_info:
                await client.get_json(f"{client.base_url}/denied")
            assert "top-secret-pw" not in str(exc_info.value)

    asyncio.run(_run())
