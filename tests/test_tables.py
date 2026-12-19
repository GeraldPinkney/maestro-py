"""Unit tests for DataTable, DataRow, and calc_optimal_page_size."""

from __future__ import annotations

import json
import pathlib
import threading
import time
from typing import Any

import httpx
import pytest

from maestro.auth import BasicAuth
from maestro.client import MaestroClient, MaestroConfig
from maestro.data_model import ColumnSchema, DataModel
from maestro.exceptions import MaestroDataError, MaestroModelError
from maestro.models import BulkOperationResult, ScenarioRef
from maestro.tables import DataRow, DataTable, calc_optimal_page_size


def _make_data_model(tmp_path: pathlib.Path) -> DataModel:
    tables_tsv = (
        "Table\tNamespace\tType\tKeyed\tIdentification Fields\n"
        "Site\tMfg\tInput\tY\tMfg::Value\n"
        "Part\tMfg\tInput\tY\tMfg::Name,Mfg::Site\n"
        "PartCustomer\tMfg\tInput\tY\tMfg::Part,Mfg::Customer\n"
    )
    fields_tsv = (
        "Table\tNamespace\tField\tFieldNameSpace\tKey\tType\treferencedTable\tRelated Namespace\n"
        "Site\tMfg\tValue\tMfg\tY\tString\t\t\n"
        "Part\tMfg\tName\tMfg\tY\tString\t\t\n"
        "Part\tMfg\tSite\tMfg\tY\tReference\tSite\tMfg\n"
        "Part\tMfg\tDescription\tMfg\tN\tString\t\t\n"
        "Part\tMfg\tCustomTag\tCustom\tN\tString\t\t\n"
        "Part\tMfg\tVecField\tMfg\tN\tCompoundVector\t\t\n"
        "Part\tMfg\tAltSite\tMfg\tN\tReference\tSite\tMfg\n"
        "PartCustomer\tMfg\tPart\tCustom\tY\tReference\tPart\tMfg\n"
        "PartCustomer\tMfg\tCustomer\tMfg\tY\tString\t\t\n"
    )
    (tmp_path / "Tables.tab").write_text(tables_tsv, encoding="utf-8")
    (tmp_path / "Fields.tab").write_text(fields_tsv, encoding="utf-8")
    return DataModel.from_directory(tmp_path)


def _make_client(handler: Any, *, max_connections: int = 4) -> MaestroClient:
    cfg = MaestroConfig(
        base_url="https://maestro.example.com/rapidresponse",
        auth=BasicAuth("ws_user", "secret-pw"),
        max_connections=max_connections,
    )
    return MaestroClient(cfg, transport=httpx.MockTransport(handler))


def test_data_row_indexing_attributes_dict_and_validation() -> None:
    cols = (
        ColumnSchema(name="Name", datatype="String", is_key=True, field_namespace="Mfg"),
        ColumnSchema(name="Site.Value", datatype="String", is_key=True, field_namespace="Mfg"),
        ColumnSchema(name="Description", datatype="String", is_key=False, field_namespace="Mfg"),
    )
    row = DataRow(["P1", "S1", "Widget"], cols)

    assert len(row) == 3
    assert row[0] == "P1"
    assert row["Site.Value"] == "S1"
    assert row.Name == "P1"
    assert row.Site_Value == "S1"
    assert row.to_list() == ["P1", "S1", "Widget"]
    assert row.to_dict() == {"Name": "P1", "Site.Value": "S1", "Description": "Widget"}
    assert (
        DataRow.from_dict({"Name": "P1", "Site.Value": "S1", "Description": "Widget"}, cols) == row
    )

    # Local mutation by index and column name
    row[2] = "Updated"
    assert row["Description"] == "Updated"
    row["Description"] = "Again"
    assert row[2] == "Again"

    with pytest.raises(MaestroDataError):
        DataRow(["only-one"], cols)
    with pytest.raises(KeyError):
        _ = row["NoSuchCol"]
    with pytest.raises(AttributeError):
        _ = row.NoSuchAttr
    with pytest.raises(MaestroDataError):
        DataRow.from_dict({"Name": "P1"}, cols)


def test_calc_optimal_page_size_handles_all_datatypes_and_bounds() -> None:
    light_cols = (ColumnSchema(name="Code", datatype="Enum", is_key=True),)
    assert calc_optimal_page_size(light_cols, suggested=500_000) == 497_500

    # Small suggested below minimum stays at suggested
    assert calc_optimal_page_size(light_cols, suggested=2_000) == 2_000

    # Heavy chunky columns (including Blob) clamp cleanly to minimum floor
    heavy_cols = tuple(
        ColumnSchema(name=f"c{i}", datatype=dt, is_key=False)
        for i, dt in enumerate(
            [
                "String",
                "String",
                "Blob",
                "DateTime",
                "Date",
                "Time",
                "Money",
                "Quantity",
                "Integer",
                "Boolean",
                "Enum",
                "CustomUnknown",
                "String",
                "String",
                "String",
            ]
        )
    )
    assert calc_optimal_page_size(heavy_cols, suggested=500_000, minimum=5_000) == 25_000

    floor_cols = (*heavy_cols, ColumnSchema(name="extra", datatype="String", is_key=False))
    assert calc_optimal_page_size(floor_cols, suggested=500_000, minimum=5_000) == 5_000

    with pytest.raises(MaestroDataError):
        calc_optimal_page_size(light_cols, suggested=0)


def test_datatable_column_resolution_explosion_and_local_only_mutations(
    tmp_path: pathlib.Path,
) -> None:
    dm = _make_data_model(tmp_path)
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={})

    with _make_client(handler) as client:
        # Default columns explode key refs and skip CompoundVector & non-key refs
        dt = DataTable(client, dm, "Mfg::Part")
        assert [c.name for c in dt.columns] == ["Name", "Site.Value", "Description", "CustomTag"]
        assert dt.refresh_count == 0
        assert calls == 0  # refresh=False default fires zero HTTP requests

        # Local mutations never fire HTTP requests
        dt.append(["P1", "S1", "Desc", "Tag1"])
        dt.extend([["P2", "S1", "", ""]])
        dt[0] = ["P1", "S1", "Edited", "Tag1"]
        dt[0]["Description"] = "Edited2"
        del dt[1]
        assert len(dt) == 1
        assert bool(dt) is True
        assert dt[0].Description == "Edited2"
        assert calls == 0

        # Invalid column fails loudly
        with pytest.raises(MaestroModelError):
            DataTable(client, dm, "Mfg::Part", columns=["Name", "DoesNotExist"])


@pytest.mark.parametrize("total_rows", [0, 1, 2, 3, 4, 9])
def test_datatable_refresh_boundary_sizes_and_concurrent_ordering(
    tmp_path: pathlib.Path,
    total_rows: int,
) -> None:
    dm = _make_data_model(tmp_path)
    page_size = 3
    lock = threading.Lock()
    get_calls: list[tuple[int, int, str]] = []
    export_open = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal export_open
        if request.method == "POST" and str(request.url).endswith("/integration/V1/bulk/export"):
            payload = json.loads(request.read().decode("utf-8"))
            assert payload["Table"] == {"Namespace": "Mfg", "Name": "Part"}
            assert payload["Fields"] == ["Name", "Site.Value", "Description"]
            export_open = total_rows > 0
            return httpx.Response(200, json={"ExportId": "#qexp99", "TotalRows": total_rows})

        assert request.method == "GET"
        assert "/integration/V1/bulk/export/qexp99" in str(request.url)
        params = dict(request.url.params)
        start = int(params["startRow"])
        size = int(params["pageSize"])
        finish = params["finishExport"]
        assert params["delimiter"] == "\t"

        with lock:
            assert export_open is True, "Export handle was already closed before this page!"
            get_calls.append((start, size, finish))

        # Introduce inverse delay on non-final pages so concurrent workers finish out of order
        if finish == "false":
            time.sleep(0.005 * max(0, total_rows - start))

        end = min(total_rows, start + size)
        # Include trailing empty tab fields to ensure split('\t') preserves column count
        rows = [f"Part_{i}\tSite_{i}\t" for i in range(start, end)]
        if finish == "true":
            with lock:
                export_open = False
        return httpx.Response(
            200, json={"ExportId": "#qexp99", "TotalRows": total_rows, "Rows": rows}
        )

    with _make_client(handler, max_connections=4) as client:
        dt = DataTable(
            client,
            dm,
            "Mfg::Part",
            columns=["Name", "Site.Value", "Description"],
            table_filter='Name = "ALL"',
        )
        fetched = dt.refresh(page_size=page_size)
        assert len(fetched) == total_rows
        assert len(dt) == total_rows
        assert [r.Name for r in dt] == [f"Part_{i}" for i in range(total_rows)]
        assert all(r.Description == "" for r in dt)

        if total_rows == 0:
            assert get_calls == []
        else:
            assert get_calls[-1][2] == "true"
            assert all(flag == "false" for _, _, flag in get_calls[:-1])
            assert export_open is False

        # Second refresh works cleanly on the same DataTable instance
        fetched2 = dt.refresh(page_size=page_size)
        assert len(fetched2) == total_rows
        assert dt.refresh_count == 2


def test_datatable_upload_and_delete_batching_namespace_qualification_and_errors(
    tmp_path: pathlib.Path,
) -> None:
    dm = _make_data_model(tmp_path)
    upload_payloads: list[dict[str, Any]] = []
    delete_payloads: list[dict[str, Any]] = []
    completed_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/integration/V1/bulk/upload"):
            upload_payloads.append(json.loads(request.read().decode("utf-8")))
            return httpx.Response(200, json={"UploadId": f"#up{len(upload_payloads)}"})
        if "/integration/V1/bulk/upload/" in url and url.endswith("/complete"):
            completed_urls.append(url)
            return httpx.Response(
                200,
                json={
                    "Results": {
                        "Status": "Success",
                        "InsertedRowCount": 2,
                        "ModifiedRowCount": 0,
                        "DeleteRowCount": 0,
                        "ErrorRowCount": 0,
                        "UnchangedRowCount": 0,
                    }
                },
            )
        if url.endswith("/integration/V1/bulk/remove"):
            delete_payloads.append(json.loads(request.read().decode("utf-8")))
            return httpx.Response(200, json={"RemovalId": f"#rm{len(delete_payloads)}"})
        if "/integration/V1/bulk/remove/" in url and url.endswith("/complete"):
            completed_urls.append(url)
            return httpx.Response(
                200,
                json={
                    "Results": {
                        "Status": "Success",
                        "InsertedRowCount": 0,
                        "ModifiedRowCount": 0,
                        "DeleteRowCount": 1,
                        "ErrorRowCount": 0,
                        "UnchangedRowCount": 0,
                    }
                },
            )
        return httpx.Response(404)

    scenario = ScenarioRef(name="Integration", scope="Public")
    with _make_client(handler) as client:
        dt = DataTable(
            client,
            dm,
            "Mfg::Part",
            columns=["Name", "Site.Value", "CustomTag"],
            scenario=scenario,
        )
        dt.extend(
            [
                ["P1", "S1", "T1"],
                ["P2", "S1", "T2"],
                ["P3", "S1", "T3"],
            ]
        )

        # Upload in batches of 2 -> 2 batches
        results = dt.upload(batch_size=2)
        assert len(results) == 2
        assert all(isinstance(r, BulkOperationResult) and r.is_success for r in results)
        assert len(upload_payloads) == 2
        # Cross-namespace field CustomTag must be qualified as Custom::CustomTag
        assert upload_payloads[0]["Fields"] == ["Name", "Site.Value", "Custom::CustomTag"]
        assert upload_payloads[0]["Scenario"] == {"Name": "Integration", "Scope": "Public"}
        assert len(upload_payloads[0]["Rows"]) == 2
        assert len(upload_payloads[1]["Rows"]) == 1
        assert any(u.endswith("/bulk/upload/up1/complete") for u in completed_urls)
        assert any(u.endswith("/bulk/upload/up2/complete") for u in completed_urls)

        # Delete explicit subset
        del_results = dt.delete([dt[0]], batch_size=2)
        assert len(del_results) == 1
        assert del_results[0].deleted == 1
        assert delete_payloads[0]["Fields"] == ["Name", "Site.Value", "Custom::CustomTag"]
        assert any(u.endswith("/bulk/remove/rm1/complete") for u in completed_urls)

        # Empty upload / delete returns [] cleanly with no extra HTTP calls
        assert dt.upload([]) == []
        assert dt.delete([]) == []


def test_datatable_upload_and_delete_fail_loudly_on_failure_or_excess_errors(
    tmp_path: pathlib.Path,
) -> None:
    dm = _make_data_model(tmp_path)

    def make_handler(status: str, error_count: int) -> Any:
        def _handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url.endswith("/bulk/upload"):
                return httpx.Response(200, json={"UploadId": "#u1"})
            if url.endswith("/bulk/remove"):
                return httpx.Response(200, json={"RemovalId": "#r1"})
            return httpx.Response(
                200,
                json={"Results": {"Status": status, "ErrorRowCount": error_count}},
            )

        return _handler

    with _make_client(make_handler("Failure", 1)) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroDataError, match="Failure"):
            dt.upload([["P1", "S1"]])

    with _make_client(make_handler("Partial Success", 2)) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroDataError, match="error"):
            dt.upload([["P1", "S1"]], max_error_rows=1)

    with _make_client(make_handler("Failure", 1)) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroDataError, match="Failure"):
            dt.delete([["P1", "S1"]])
