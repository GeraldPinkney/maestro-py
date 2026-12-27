"""Unit tests for DataTable, DataRow, and calc_optimal_page_size."""

from __future__ import annotations

import json
import logging
import pathlib
import threading
import time
from typing import Any

import httpx
import pytest

from maestro.auth import BasicAuth
from maestro.client import MaestroClient, MaestroConfig
from maestro.data_model import ColumnSchema, DataModel
from maestro.exceptions import MaestroDataError, MaestroHTTPError, MaestroModelError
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
    upload_init_payloads: list[dict[str, Any]] = []
    upload_stage_payloads: list[tuple[str, dict[str, Any]]] = []
    delete_init_payloads: list[dict[str, Any]] = []
    delete_stage_payloads: list[tuple[str, dict[str, Any]]] = []
    completed_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/integration/V1/bulk/upload"):
            upload_init_payloads.append(json.loads(request.read().decode("utf-8")))
            return httpx.Response(200, json={"UploadId": f"#up{len(upload_init_payloads)}"})
        if "/integration/V1/bulk/upload/" in url and url.endswith("/complete"):
            completed_urls.append(url)
            return httpx.Response(
                200,
                json={
                    "Results": {
                        "Status": "Success",
                        "InsertedRowCount": 3,
                        "ModifiedRowCount": 0,
                        "DeleteRowCount": 0,
                        "ErrorRowCount": 0,
                        "UnchangedRowCount": 0,
                    }
                },
            )
        if "/integration/V1/bulk/upload/" in url:
            upload_stage_payloads.append((url, json.loads(request.read().decode("utf-8"))))
            return httpx.Response(200, json={"UploadId": "#up1"})
        if url.endswith("/integration/V1/bulk/remove"):
            delete_init_payloads.append(json.loads(request.read().decode("utf-8")))
            return httpx.Response(200, json={"RemovalId": f"#rm{len(delete_init_payloads)}"})
        if "/integration/V1/bulk/remove/" in url and url.endswith("/complete"):
            completed_urls.append(url)
            return httpx.Response(
                200,
                json={
                    "Results": {
                        "Status": "Success",
                        "InsertedRowCount": 0,
                        "ModifiedRowCount": 0,
                        "DeleteRowCount": 3,
                        "ErrorRowCount": 0,
                        "UnchangedRowCount": 0,
                    }
                },
            )
        if "/integration/V1/bulk/remove/" in url:
            delete_stage_payloads.append((url, json.loads(request.read().decode("utf-8"))))
            return httpx.Response(200, json={"RemovalId": "#rm1"})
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

        # Upload 3 rows with batch_size=2 -> 1 init (2 rows), 1 stage (1 row), 1 /complete
        results = dt.upload(batch_size=2)
        assert len(results) == 1
        assert isinstance(results[0], BulkOperationResult)
        assert results[0].is_success is True
        assert results[0].inserted == 3
        assert len(upload_init_payloads) == 1
        # Cross-namespace field CustomTag must be qualified as Custom::CustomTag
        assert upload_init_payloads[0]["Fields"] == ["Name", "Site.Value", "Custom::CustomTag"]
        assert upload_init_payloads[0]["Scenario"] == {"Name": "Integration", "Scope": "Public"}
        assert len(upload_init_payloads[0]["Rows"]) == 2
        assert len(upload_stage_payloads) == 1
        assert upload_stage_payloads[0][0].endswith("/integration/V1/bulk/upload/up1")
        assert upload_stage_payloads[0][1] == {"Rows": [{"Values": ["P3", "S1", "T3"]}]}
        assert completed_urls == [
            "https://maestro.example.com/rapidresponse/integration/V1/bulk/upload/up1/complete"
        ]

        # Delete 3 rows with batch_size=2 -> 1 init (2 rows), 1 stage (1 row), 1 /complete
        del_results = dt.delete(list(dt), batch_size=2)
        assert len(del_results) == 1
        assert del_results[0].deleted == 3
        assert len(delete_init_payloads) == 1
        assert delete_init_payloads[0]["Fields"] == ["Name", "Site.Value", "Custom::CustomTag"]
        assert len(delete_init_payloads[0]["Rows"]) == 2
        assert len(delete_stage_payloads) == 1
        assert delete_stage_payloads[0][0].endswith("/integration/V1/bulk/remove/rm1")
        assert delete_stage_payloads[0][1] == {"Rows": [{"Values": ["P3", "S1", "T3"]}]}
        assert completed_urls[-1].endswith("/bulk/remove/rm1/complete")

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


def test_datatable_nested_reference_inputs_on_packaged_independent_demand() -> None:
    """Parity with legacy DataTableTests: nested reference column paths explode cleanly."""
    dm = DataModel.from_package()
    with _make_client(lambda _req: httpx.Response(200, json={})) as client:
        cols = [
            "Order.Id",
            "Order.Site",
            "Order.Type.ControlSet.Value",
            "Order.Type",
            "Line",
            "Part.Name",
            "Part.Site",
            "DueDate",
            "Quantity",
        ]
        dt = DataTable(client, dm, "Mfg::IndependentDemand", columns=cols)
        col_names = [c.name for c in dt.columns]
        assert "Order.Id" in col_names
        assert "Order.Site.Value" in col_names
        assert "Order.Type.ControlSet.Value" in col_names
        assert "Order.Type.Value" in col_names
        assert "Part.Site.Value" in col_names
        assert "DueDate" in col_names
        assert "Quantity" in col_names


def test_datatable_and_datarow_helpers_slicing_validation_and_error_guards(
    tmp_path: pathlib.Path,
) -> None:
    dm = _make_data_model(tmp_path)
    cols = (
        ColumnSchema(name="Name", datatype="String", is_key=True, field_namespace="Mfg"),
        ColumnSchema(name="Site.Value", datatype="String", is_key=True, field_namespace="Mfg"),
    )
    row = DataRow(["P1", "S1"], cols)
    assert row[0:2] == ["P1", "S1"]
    assert row == ["P1", "S1"]
    assert (row == 123) is False
    assert "P1" in repr(row)
    assert json.loads(json.dumps(row.to_dict())) == {"Name": "P1", "Site.Value": "S1"}
    with pytest.raises(KeyError):
        row["Missing"] = "x"

    with pytest.raises(MaestroDataError):
        calc_optimal_page_size(cols, suggested=10, minimum=0)

    def refresh_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"ExportId": "#qe1", "TotalRows": 2})
        start = int(request.url.params["startRow"])
        size = int(request.url.params["pageSize"])
        all_rows = ["P1\tS1", "P2\tS1"]
        return httpx.Response(200, json={"Rows": all_rows[start : start + size]})

    with _make_client(refresh_handler, max_connections=1) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"], refresh=True)
        assert dt.client is client
        assert dt.schema.ref.qualified_name == "Mfg::Part"
        assert dt.ref.qualified_name == "Mfg::Part"
        assert len(dt.rows) == 2
        assert len(dt[0:1]) == 1
        assert "Mfg::Part" in repr(dt)

        dt.scenario = ScenarioRef("Integration", "Public")
        assert dt.scenario == ScenarioRef("Integration", "Public")
        dt.table_filter = 'Name = "P1"'
        assert dt.table_filter == 'Name = "P1"'

        # Sequential leading-page path when max_connections=1 and >1 pages
        assert len(dt.refresh(page_size=1)) == 2

        # Mismatched DataRow columns rejected
        other_row = DataRow(["X"], (cols[0],))
        with pytest.raises(MaestroDataError, match="do not match"):
            dt.append(other_row)

        # Invalid arguments fail loudly
        with pytest.raises(MaestroDataError):
            dt.refresh(page_size=0)
        with pytest.raises(MaestroDataError):
            dt.upload([["P1", "S1"]], batch_size=0)
        with pytest.raises(MaestroDataError):
            dt.upload([["P1", "S1"]], max_error_rows=-1)

        # CompoundVector-only selection leaves zero exportable columns
        with pytest.raises(MaestroDataError, match="No exportable columns"):
            DataTable(client, dm, "Mfg::Part", columns=["VecField"])

    # Malformed export & upload responses fail loudly
    for bad_resp in (
        {"TotalRows": -1},
        {"TotalRows": 1},
    ):
        with _make_client(lambda _req, r=bad_resp: httpx.Response(200, json=r)) as bad_client:
            dt_bad = DataTable(bad_client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
            with pytest.raises(MaestroDataError):
                dt_bad.refresh()

    def bad_page_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"ExportId": "#q1", "TotalRows": 1})
        return httpx.Response(200, json={"Rows": [123]})

    with _make_client(bad_page_handler) as bad_page_client:
        dt_bp = DataTable(bad_page_client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroDataError, match="tab-delimited"):
            dt_bp.refresh()

    with _make_client(lambda _req: httpx.Response(200, json={})) as bad_up_client:
        dt_up = DataTable(bad_up_client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroDataError, match="UploadId"):
            dt_up.upload([["P1", "S1"]])

    # Bulk /complete Errors details are surfaced in MaestroDataError
    def err_detail_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/complete"):
            return httpx.Response(
                200,
                json={
                    "Results": {
                        "Status": "Failure",
                        "ErrorRowCount": 1,
                        "Errors": [{"Row": 0, "Column": -1, "Message": "Missing ref BuyerCode"}],
                    }
                },
            )
        return httpx.Response(200, json={"UploadId": "#qu_err"})

    with _make_client(err_detail_handler) as err_client:
        dt_err = DataTable(err_client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroDataError, match="Missing ref BuyerCode") as exc_info:
            dt_err.upload([["P1", "S1"]])
        assert exc_info.value.details is not None
        assert exc_info.value.details["row_errors"] == [
            {"Row": 0, "Column": -1, "Message": "Missing ref BuyerCode"}
        ]


def test_datatable_refresh_qualifies_cross_namespace_fields_and_unescapes_delimiters(
    tmp_path: pathlib.Path,
) -> None:
    """Issue #35: bulk export qualifies cross-namespace fields and unescapes \\t delimiters."""
    dm = _make_data_model(tmp_path)
    export_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url).endswith("/integration/V1/bulk/export"):
            export_payloads.append(json.loads(request.read().decode("utf-8")))
            return httpx.Response(200, json={"ExportId": "#qesc1", "TotalRows": 4})

        return httpx.Response(
            200,
            json={
                "ExportId": "#qesc1",
                "TotalRows": 4,
                "Rows": [
                    # Escaped tab inside Description, plus literal Windows path backslash
                    "P1\tS1\tColA\\\tColB\tC:\\Users\\demo",
                    # Multiple escaped tabs + UNC path preserved byte-identically
                    "P2\tS1\tA\\\tB\\\tC\t\\\\server\\share\\file",
                    # Trailing empty field + single wire CRLF stripped cleanly
                    "P3\tS1\tPlain\t\r\n",
                    # Trailing newline inside final Note value preserved (only one wire LF stripped)
                    "P4\tS1\tNote\tLine1\nLine2\n\n",
                ],
            },
        )

    with _make_client(handler) as client:
        dt = DataTable(
            client,
            dm,
            "Mfg::Part",
            columns=["Name", "Site.Value", "Description", "CustomTag"],
        )
        rows = dt.refresh()

    # Cross-namespace field CustomTag must be qualified on bulk export too
    assert len(export_payloads) == 1
    assert export_payloads[0]["Fields"] == [
        "Name",
        "Site.Value",
        "Description",
        "Custom::CustomTag",
    ]

    assert len(rows) == 4
    assert rows[0].to_dict() == {
        "Name": "P1",
        "Site.Value": "S1",
        "Description": "ColA\tColB",
        "CustomTag": r"C:\Users\demo",
    }
    assert rows[1].to_dict() == {
        "Name": "P2",
        "Site.Value": "S1",
        "Description": "A\tB\tC",
        "CustomTag": r"\\server\share\file",
    }
    assert rows[2].to_dict() == {
        "Name": "P3",
        "Site.Value": "S1",
        "Description": "Plain",
        "CustomTag": "",
    }
    assert rows[3].to_dict() == {
        "Name": "P4",
        "Site.Value": "S1",
        "Description": "Note",
        "CustomTag": "Line1\nLine2\n",
    }


def test_data_row_normalizes_none_to_empty_string() -> None:
    """Issue #35: None values normalize to '' rather than literal 'None'."""
    cols = (
        ColumnSchema(name="Name", datatype="String", is_key=True, field_namespace="Mfg"),
        ColumnSchema(name="Description", datatype="String", is_key=False, field_namespace="Mfg"),
    )
    row = DataRow(["P1", None], cols)
    assert row["Description"] == ""
    assert row.to_list() == ["P1", ""]

    from_dict_row = DataRow.from_dict({"Name": "P1", "Description": None}, cols)
    assert from_dict_row["Description"] == ""

    row["Description"] = "Set"
    assert row["Description"] == "Set"
    row["Description"] = None
    assert row["Description"] == ""
    row[1] = "Again"
    row[1] = None
    assert row[1] == ""


def test_datatable_cancel_export_and_mid_pagination_error_cleanup(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Issue #36: cancel_export() calls DELETE and refresh() cancels on mid-pagination error."""
    dm = _make_data_model(tmp_path)
    deleted_urls: list[str] = []

    def cancel_only_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            deleted_urls.append(str(request.url))
            return httpx.Response(204)
        return httpx.Response(404)

    with _make_client(cancel_only_handler) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        dt.cancel_export("#qexp_manual")

    assert deleted_urls == [
        "https://maestro.example.com/rapidresponse/integration/V1/bulk/export/qexp_manual"
    ]

    # Multi-page concurrent refresh fails on page 2 -> issues DELETE and preserves primary error
    deleted_urls.clear()
    delete_status = 204

    def failing_page_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"ExportId": "#qexp_fail", "TotalRows": 6})
        if request.method == "DELETE":
            deleted_urls.append(str(request.url))
            return httpx.Response(
                delete_status, text="already closed" if delete_status != 204 else ""
            )
        start = int(request.url.params["startRow"])
        if start == 2:
            return httpx.Response(503, text="Maestro temporarily unavailable")
        return httpx.Response(200, json={"Rows": ["P0\tS0", "P1\tS1"]})

    with _make_client(failing_page_handler, max_connections=3) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroHTTPError) as exc_info:
            dt.refresh(page_size=2)

    assert exc_info.value.status_code == 503
    assert deleted_urls == [
        "https://maestro.example.com/rapidresponse/integration/V1/bulk/export/qexp_fail"
    ]

    # When DELETE itself fails (HTTP 404), primary error is NOT masked and DEBUG event is logged
    deleted_urls.clear()
    delete_status = 404
    with (
        caplog.at_level(logging.DEBUG, logger="maestro.tables"),
        _make_client(failing_page_handler, max_connections=1) as client,
    ):
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroHTTPError) as exc_info2:
            dt.refresh(page_size=2)

    assert exc_info2.value.status_code == 503
    assert deleted_urls == [
        "https://maestro.example.com/rapidresponse/integration/V1/bulk/export/qexp_fail"
    ]
    assert any("bulk_export_cancel_failed" in r.getMessage() for r in caplog.records)


def test_datatable_bulk_write_cancels_handle_on_mid_staging_error(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Issue #38: mid-staging upload/delete errors cancel the handle via DELETE."""
    dm = _make_data_model(tmp_path)
    deleted_urls: list[str] = []
    completed_urls: list[str] = []
    delete_status = 204

    def failing_stage_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "DELETE":
            deleted_urls.append(url)
            return httpx.Response(delete_status, text="gone" if delete_status != 204 else "")
        if url.endswith("/integration/V1/bulk/upload"):
            return httpx.Response(200, json={"UploadId": "#up_abort"})
        if url.endswith("/integration/V1/bulk/remove"):
            return httpx.Response(200, json={"RemovalId": "#rm_abort"})
        if url.endswith("/complete"):
            completed_urls.append(url)
            return httpx.Response(200, json={"Results": {"Status": "Success"}})
        # Staging chunk 2 fails with 503
        return httpx.Response(503, text="temporary overload")

    rows = [["P1", "S1"], ["P2", "S1"], ["P3", "S1"]]

    # 1. Upload chunk 2 failure -> DELETE /bulk/upload/up_abort, never /complete
    with _make_client(failing_stage_handler) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroHTTPError) as exc_info:
            dt.upload(rows, batch_size=2)

    assert exc_info.value.status_code == 503
    assert deleted_urls == [
        "https://maestro.example.com/rapidresponse/integration/V1/bulk/upload/up_abort"
    ]
    assert completed_urls == []

    # 2. Delete chunk 2 failure where DELETE itself returns 404 -> primary 503 preserved + DEBUG log
    deleted_urls.clear()
    delete_status = 404
    with (
        caplog.at_level(logging.DEBUG, logger="maestro.tables"),
        _make_client(failing_stage_handler) as client,
    ):
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroHTTPError) as exc_info2:
            dt.delete(rows, batch_size=2)

    assert exc_info2.value.status_code == 503
    assert deleted_urls == [
        "https://maestro.example.com/rapidresponse/integration/V1/bulk/remove/rm_abort"
    ]
    assert completed_urls == []
    assert any("bulk_write_cancel_failed" in r.getMessage() for r in caplog.records)

    # 3. /complete returning Status='Failure' must NOT issue a redundant DELETE
    deleted_urls.clear()

    def complete_failure_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "DELETE":
            deleted_urls.append(url)
            return httpx.Response(204)
        if url.endswith("/integration/V1/bulk/upload"):
            return httpx.Response(200, json={"UploadId": "#up_fail"})
        if url.endswith("/complete"):
            return httpx.Response(
                200,
                json={"Results": {"Status": "Failure", "ErrorRowCount": 1}},
            )
        return httpx.Response(200, json={"UploadId": "#up_fail"})

    with _make_client(complete_failure_handler) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroDataError, match="Failure"):
            dt.upload(rows, batch_size=2)

    assert deleted_urls == []


def test_datatable_currency_and_unit_of_measure_payloads(tmp_path: pathlib.Path) -> None:
    """Issue #44: Currency and UnitOfMeasure serialize only when set and support overrides."""
    dm = _make_data_model(tmp_path)
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            payloads.append(json.loads(request.read().decode("utf-8")))
            return httpx.Response(200, json={"ExportId": "#e_curr", "TotalRows": 0})
        raise AssertionError("Should not GET when TotalRows == 0")

    with _make_client(handler) as client:
        dt = DataTable(
            client,
            dm,
            "Mfg::Part",
            columns=["Name", "Site.Value"],
            currency="USD",
            unit_of_measure="LB",
        )
        assert dt.currency == "USD"
        assert dt.unit_of_measure == "LB"
        dt.refresh()
        dt.refresh(currency="EUR", unit_of_measure="KG")
        dt.currency = None
        dt.unit_of_measure = None
        dt.refresh()

    assert payloads[0]["Currency"] == "USD"
    assert payloads[0]["UnitOfMeasure"] == "LB"
    assert payloads[1]["Currency"] == "EUR"
    assert payloads[1]["UnitOfMeasure"] == "KG"
    assert "Currency" not in payloads[2]
    assert "UnitOfMeasure" not in payloads[2]


def test_datatable_iter_pages_and_iter_rows_stream_and_cancel_on_early_exit(
    tmp_path: pathlib.Path,
) -> None:
    """Issue #44: iter_pages()/iter_rows() stream lazily and cancel server handle on early exit."""
    dm = _make_data_model(tmp_path)
    gets: list[tuple[str, str]] = []
    deletes: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"ExportId": "#e_stream", "TotalRows": 5})
        if request.method == "DELETE":
            deletes.append(str(request.url))
            return httpx.Response(204)
        start = request.url.params["startRow"]
        finish = request.url.params["finishExport"]
        gets.append((start, finish))
        start_i = int(start)
        count = min(2, 5 - start_i)
        rows = [f"P{start_i + i}\tS1" for i in range(count)]
        return httpx.Response(200, json={"Rows": rows})

    with _make_client(handler) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])

        # Full consumption finishes cleanly with finishExport=true on last page, zero DELETEs
        pages = list(dt.iter_pages(page_size=2))
        assert [[r["Name"] for r in p] for p in pages] == [["P0", "P1"], ["P2", "P3"], ["P4"]]
        assert gets == [("0", "false"), ("2", "false"), ("4", "true")]
        assert deletes == []

        # Early exit mid-stream cancels export handle immediately via DELETE
        gets.clear()
        deletes.clear()
        gen = dt.iter_rows(page_size=2)
        first = next(gen)
        assert first["Name"] == "P0"
        gen.close()
        assert gets == [("0", "false")]
        assert deletes == [
            "https://maestro.example.com/rapidresponse/integration/V1/bulk/export/e_stream"
        ]

        # Zero-row export yields nothing and makes zero GET/DELETE calls
        gets.clear()
        deletes.clear()

    def empty_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"ExportId": "#e_empty", "TotalRows": 0})
        raise AssertionError(f"Unexpected {request.method}")

    with _make_client(empty_handler) as empty_client:
        dt_empty = DataTable(empty_client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        assert list(dt_empty.iter_rows(page_size=2)) == []


def test_datatable_export_page_single_call_inline_export(tmp_path: pathlib.Path) -> None:
    """Issue #44: export_page() fetches small slices in one POST with FinishExport=true."""
    dm = _make_data_model(tmp_path)
    requests_seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        body = json.loads(request.read().decode("utf-8"))
        requests_seen.append((str(request.url), body))
        return httpx.Response(
            200,
            json={
                "ExportId": "#e_inline",
                "TotalRows": 2,
                "Rows": ["P1\tS1", "P2\tS2"],
            },
        )

    with _make_client(handler) as client:
        dt = DataTable(
            client,
            dm,
            "Mfg::Part",
            columns=["Name", "Site.Value"],
            currency="USD",
        )
        rows = dt.export_page(page_size=10, start_row=0)
        assert [r.to_dict() for r in rows] == [
            {"Name": "P1", "Site.Value": "S1"},
            {"Name": "P2", "Site.Value": "S2"},
        ]
        assert len(requests_seen) == 1
        sent = requests_seen[0][1]
        assert sent["PageSize"] == 10
        assert sent["StartRow"] == 0
        assert sent["Delimiter"] == "\t"
        assert sent["FinishExport"] is True
        assert sent["Currency"] == "USD"

        with pytest.raises(MaestroDataError, match="page_size"):
            dt.export_page(page_size=0)
        with pytest.raises(MaestroDataError, match="page_size"):
            dt.export_page(page_size=500_001)
        with pytest.raises(MaestroDataError, match="start_row"):
            dt.export_page(page_size=10, start_row=-1)


def test_get_bulk_table_order_parses_and_sorts_table_refs() -> None:
    """Issue #46: GET /integration/V1/bulk/tableorder returns TableRefs ordered parent-first."""
    from maestro import TableRef, get_bulk_table_order

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "Mfg::ScheduledReceipt": 339,
                "Mfg::Part": 256,
                "Core::Site": 12,
                "Mfg::PartCustomer": 256,
            },
        )

    with _make_client(handler) as client:
        order = get_bulk_table_order(client)

    assert seen_urls == ["https://maestro.example.com/rapidresponse/integration/V1/bulk/tableorder"]
    assert order == [
        TableRef("Core", "Site"),
        TableRef("Mfg", "Part"),
        TableRef("Mfg", "PartCustomer"),
        TableRef("Mfg", "ScheduledReceipt"),
    ]

    # Malformed order value fails loud
    with (
        _make_client(lambda _req: httpx.Response(200, json={"Mfg::Part": "bad"})) as bad_client,
        pytest.raises(MaestroDataError, match="tableorder"),
    ):
        get_bulk_table_order(bad_client)


def test_datatable_data_update_stages_batches_parses_cascade_counts_and_cancels_on_error(
    tmp_path: pathlib.Path,
) -> None:
    """Issue #46: full data update via /bulk/dataupdate stages chunks, commits, and rolls back."""
    dm = _make_data_model(tmp_path)
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read().decode("utf-8")) if request.content else None
        calls.append((request.method, str(request.url), body))
        url = str(request.url)
        if url.endswith("/integration/V1/bulk/dataupdate"):
            return httpx.Response(200, json={"DataUpdateId": "#du_001"})
        if url.endswith("/integration/V1/bulk/dataupdate/du_001"):
            return httpx.Response(200, json={"DataUpdateId": "#du_001"})
        if url.endswith("/integration/V1/bulk/dataupdate/du_001/complete"):
            return httpx.Response(
                200,
                json={
                    "DataUpdateId": "du_001",
                    "Results": {
                        "Status": "Success",
                        "AutoCreated": {"Mfg::Site": 1},
                        "CascadeDeleted": {"Mfg::ScheduledReceipt": 5},
                        "InsertedRowCount": 2,
                        "ModifiedRowCount": 1,
                        "DeleteRowCount": 3,
                        "ErrorRowCount": 0,
                        "UnchangedRowCount": 0,
                        "Errors": [],
                    },
                },
            )
        raise AssertionError(f"Unexpected {request.method} {url}")

    with _make_client(handler) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        results = dt.data_update(
            [["P1", "S1"], ["P2", "S1"], ["P3", "S2"]],
            data_source="ERP",
            data_file="Part.tab",
            batch_size=2,
        )

    assert len(results) == 1
    res = results[0]
    assert res.is_success is True
    assert res.inserted == 2
    assert res.modified == 1
    assert res.deleted == 3
    assert res.auto_created == {"Mfg::Site": 1}
    assert res.cascade_deleted == {"Mfg::ScheduledReceipt": 5}

    assert [c[1] for c in calls] == [
        "https://maestro.example.com/rapidresponse/integration/V1/bulk/dataupdate",
        "https://maestro.example.com/rapidresponse/integration/V1/bulk/dataupdate/du_001",
        "https://maestro.example.com/rapidresponse/integration/V1/bulk/dataupdate/du_001/complete",
    ]
    assert calls[0][2] is not None
    assert calls[0][2]["DataUpdate"] == {"DataSource": "ERP", "DataFile": "Part.tab"}
    assert len(calls[0][2]["Rows"]) == 2
    assert calls[1][2] == {"Rows": [{"Values": ["P3", "S2"]}]}

    # Empty rows full-replace clears records for the source/file (still calls POST + /complete)
    calls.clear()
    with _make_client(handler) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        empty_res = dt.data_update([], data_source="ERP", data_file="Part.tab")
    assert len(empty_res) == 1
    assert calls[0][2] is not None
    assert calls[0][2]["Rows"] == []

    # Validation and staging error cancellation
    deleted_urls: list[str] = []

    def fail_stage_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "DELETE":
            deleted_urls.append(url)
            return httpx.Response(204)
        if url.endswith("/integration/V1/bulk/dataupdate"):
            return httpx.Response(200, json={"DataUpdateId": "#du_err"})
        return httpx.Response(503, text="unavailable")

    with _make_client(fail_stage_handler) as client:
        dt = DataTable(client, dm, "Mfg::Part", columns=["Name", "Site.Value"])
        with pytest.raises(MaestroDataError, match="data_source"):
            dt.data_update([], data_source="", data_file="Part.tab")
        with pytest.raises(MaestroDataError, match="data_file"):
            dt.data_update([], data_source="ERP", data_file="  ")
        with pytest.raises(MaestroHTTPError):
            dt.data_update(
                [["P1", "S1"], ["P2", "S1"]],
                data_source="ERP",
                data_file="Part.tab",
                batch_size=1,
            )

    assert deleted_urls == [
        "https://maestro.example.com/rapidresponse/integration/V1/bulk/dataupdate/du_err"
    ]
