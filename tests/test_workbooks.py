"""Unit tests for Workbook, Worksheet, WorksheetColumn, WorksheetRow, and Cell."""

from __future__ import annotations

import datetime
import json
import logging
from typing import Any

import httpx
import pytest

from maestro.auth import BasicAuth
from maestro.client import MaestroClient, MaestroConfig
from maestro.exceptions import MaestroConfigError, MaestroDataError, MaestroHTTPError
from maestro.models import FilterRef, ScenarioRef, WorkbookRef, WorksheetImportResult
from maestro.workbooks import Cell, Workbook, Worksheet, WorksheetColumn, WorksheetRow


def _make_client(
    handler: Any,
    *,
    worksheets_script: str | None = None,
    variables_script: str | None = None,
    max_connections: int = 4,
) -> MaestroClient:
    cfg = MaestroConfig(
        base_url="https://maestro.example.com/rapidresponse",
        auth=BasicAuth("ws_user", "secret-pw"),
        max_connections=max_connections,
        worksheets_script=worksheets_script,
        variables_script=variables_script,
    )
    return MaestroClient(cfg, transport=httpx.MockTransport(handler))


def test_cell_editable_readonly_and_deterministic_date_formatting() -> None:
    ro = Cell(value="P1", datatype="String", column_id="Part", header="Part", is_editable=False)
    assert ro.value == "P1"
    assert ro.is_editable is False
    assert bool(ro) is True
    with pytest.raises(MaestroDataError):
        ro.value = "P2"

    ed = Cell(value="10", datatype="Quantity", column_id="Qty", header="Qty", is_editable=True)
    ed.value = "25"
    assert ed.value == "25"
    assert str(ed) == "25"

    fixed_today = datetime.date(2026, 3, 9)
    assert Cell("Undefined", "Date", "Due", "Due", True).formatted_value(today=fixed_today) == ""
    assert (
        Cell("Future", "Date", "Due", "Due", True).formatted_value(today=fixed_today) == "31-12-99"
    )
    assert Cell("Past", "Date", "Due", "Due", True).formatted_value(today=fixed_today) == "01-01-70"
    assert (
        Cell("Today", "Date", "Due", "Due", True).formatted_value(today=fixed_today) == "09-03-26"
    )
    assert (
        Cell("2024-06-07", "Date", "Due", "Due", True).formatted_value(today=fixed_today)
        == "07-06-24"
    )
    # Non-ISO / already formatted date strings pass through safely without IndexError
    assert (
        Cell("07-06-24", "Date", "Due", "Due", True).formatted_value(today=fixed_today)
        == "07-06-24"
    )
    assert Cell("", "Date", "Due", "Due", True).formatted_value(today=fixed_today) == ""


def test_worksheet_column_and_row_operations() -> None:
    cols = (
        WorksheetColumn.from_api_dict(
            {"Id": "Part", "Header": "Part Name", "DataType": "String", "IsEditable": False}
        ),
        WorksheetColumn.from_api_dict(
            {"Id": "Qty", "Header": "Quantity", "DataType": "Quantity", "IsEditable": True}
        ),
    )
    row = WorksheetRow(["P1", "100"], cols)
    assert len(row) == 2
    assert row[0] == "P1"
    assert row["Qty"] == "100"
    assert row.Part == "P1"
    assert row.to_list() == ["P1", "100"]
    assert row.to_dict() == {"Part": "P1", "Qty": "100"}

    cells = row.cells()
    assert len(cells) == 2
    assert cells[0].is_editable is False
    assert cells[1].is_editable is True

    row["Qty"] = "250"
    assert row[1] == "250"

    with pytest.raises(MaestroDataError):
        WorksheetRow(["only-one"], cols)
    with pytest.raises(KeyError):
        _ = row["Missing"]
    with pytest.raises(AttributeError):
        _ = row.Missing


def test_worksheet_refresh_sequential_paging_encoding_and_zero_rows() -> None:
    get_starts: list[int] = []
    seen_params: list[dict[str, str]] = []
    total_rows = 5

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url).endswith("/integration/V1/data/workbook"):
            payload = json.loads(request.read().decode("utf-8"))
            wb_params = payload["WorkbookParameters"]
            assert wb_params["Workbook"] == {"Name": "Sales & Ops", "Scope": "Private"}
            assert wb_params["WorksheetNames"] == ["Q1 #1 Sheet"]
            assert wb_params["FilterExpression"] == 'Name = "P1"'
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": "Q1 #1 Sheet",
                            "QueryHandle": {"QueryID": "#qws123"},
                            "TotalRowCount": total_rows,
                            "Columns": [
                                {
                                    "Id": "Part",
                                    "Header": "Part",
                                    "DataType": "String",
                                    "IsEditable": False,
                                },
                                {
                                    "Id": "Qty",
                                    "Header": "Qty",
                                    "DataType": "Quantity",
                                    "IsEditable": True,
                                },
                            ],
                        }
                    ]
                },
            )

        assert request.method == "GET"
        params = dict(request.url.params)
        seen_params.append(params)
        start = int(params["startRow"])
        size = int(params["pageSize"])
        get_starts.append(start)
        end = min(total_rows, start + size)
        return httpx.Response(
            200,
            json={"Rows": [{"Values": [f"P{i}", str(i * 10)]} for i in range(start, end)]},
        )

    with _make_client(handler) as client:
        ws = Worksheet(
            client,
            WorkbookRef(name="Sales & Ops", scope="Private"),
            "Q1 #1 Sheet",
            filter_expression='Name = "P1"',
        )
        rows = ws.refresh(page_size=2, output_format="Worksheet")
        assert len(rows) == 5
        assert [r.Part for r in ws] == ["P0", "P1", "P2", "P3", "P4"]
        assert get_starts == [0, 2, 4]
        assert seen_params[0]["queryId"] == "qws123"
        assert seen_params[0]["workbookName"] == "Sales & Ops"
        assert seen_params[0]["workbookScope"] == "Private"
        assert seen_params[0]["worksheetName"] == "Q1 #1 Sheet"
        assert seen_params[0]["outputFormat"] == "Worksheet"

        # Changing scenario/site_group/filter updates config locally without firing HTTP
        prev_calls = len(seen_params)
        ws.scenario = ScenarioRef("Integration", "Public")
        ws.site_group = "NA"
        ws.filter_ref = FilterRef("Make Parts", "Public")
        assert len(seen_params) == prev_calls

        # Zero rows must issue zero GET calls
        total_rows = 0
        get_starts.clear()
        empty = ws.refresh(page_size=2)
        assert empty == []
        assert len(ws) == 0
        assert get_starts == []


def test_worksheet_cancel_query_calls_delete_endpoint() -> None:
    deleted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            deleted.append(str(request.url))
            return httpx.Response(204)
        return httpx.Response(404)

    with _make_client(handler) as client:
        ws = Worksheet(client, "Orders", "Actual Orders")
        ws.cancel_query("#qabc999")

    assert deleted == [
        "https://maestro.example.com/rapidresponse/integration/V1/data/worksheet/qabc999"
    ]


def test_worksheet_upload_chunks_properly_supports_options_and_fails_loudly() -> None:
    sent_payloads: list[dict[str, Any]] = []
    fail_mode = False

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url).endswith("/integration/V1/data/workbook/import")
        payload = json.loads(request.read().decode("utf-8"))
        sent_payloads.append(payload)
        if fail_mode:
            return httpx.Response(
                200,
                json={
                    "Success": False,
                    "Worksheets": [
                        {
                            "WorksheetName": "Orders by Week",
                            "ImportedRowCount": 1,
                            "ErrorRowCount": 1,
                            "Errors": [{"Message": "Not editable"}],
                        }
                    ],
                },
            )
        count = len(payload["Rows"])
        return httpx.Response(
            200,
            json={
                "Success": True,
                "Worksheets": [
                    {
                        "WorksheetName": "Orders by Week",
                        "ImportedRowCount": count,
                        "InsertedRowCount": count,
                        "ModifiedRowCount": 0,
                        "DeletedRowCount": 0,
                        "ErrorRowCount": 0,
                        "Errors": [],
                    }
                ],
            },
        )

    with _make_client(handler) as client:
        ws = Worksheet(
            client,
            "Order Definitions",
            "Orders by Week",
            variable_values={"customer": "eBikes.com"},
        )
        # Upload 5 rows with chunk_size=2 -> chunks of 2, 2, 1 (NOT 5, 5, 5!)
        rows_to_upload = [[f"P{i}", str(i)] for i in range(5)]
        results = ws.upload(
            rows_to_upload,
            chunk_size=2,
            preserve_data_origin=True,
            columns_spec=[{}, {"Header": "07-27-20"}],
        )

        assert len(results) == 3
        assert all(isinstance(r, WorksheetImportResult) and r.success for r in results)
        assert [len(p["Rows"]) for p in sent_payloads] == [2, 2, 1]
        assert sent_payloads[0]["PreserveDataOrigin"] is True
        assert sent_payloads[0]["Columns"] == [{}, {"Header": "07-27-20"}]
        assert sent_payloads[0]["WorkbookParameters"]["VariableValues"] == {
            "customer": "eBikes.com"
        }

        # Empty upload fires zero HTTP requests
        assert ws.upload([]) == []
        assert len(sent_payloads) == 3

        # Failed import raises MaestroDataError loudly
        fail_mode = True
        with pytest.raises(MaestroDataError, match="import"):
            ws.upload([["Bad", "Row"]])


def test_workbook_explicit_and_script_discovery_parallel_refresh_and_propagation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/integration/V1/script/Public/GP.GetWorkbook.Worksheets" in url:
            return httpx.Response(200, json={"Console": "", "Value": '"Sheet One", "Sheet Two"'})
        if "/integration/V1/script/Public/GP.GetWorkbook.Variables" in url:
            return httpx.Response(
                200,
                json={
                    "Console": "",
                    "Value": '{"name": "customer", "defaultValue": "eBikes.com"}',
                },
            )
        if request.method == "POST" and url.endswith("/integration/V1/data/workbook"):
            payload = json.loads(request.read().decode("utf-8"))
            ws_name = payload["WorkbookParameters"]["WorksheetNames"][0]
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": ws_name,
                            "QueryHandle": {"QueryID": f"#q_{ws_name}"},
                            "TotalRowCount": 1,
                            "Columns": [
                                {
                                    "Id": "ColA",
                                    "Header": "Col A",
                                    "DataType": "String",
                                    "IsEditable": False,
                                }
                            ],
                        }
                    ]
                },
            )
        params = dict(request.url.params)
        return httpx.Response(
            200,
            json={"Rows": [{"Values": [f"val_{params['worksheetName']}"]}]},
        )

    # Without worksheet_names or worksheets_script -> MaestroConfigError
    with _make_client(handler) as plain_client, pytest.raises(MaestroConfigError):
        Workbook(plain_client, "Orders")

    with _make_client(
        handler,
        worksheets_script="GP.GetWorkbook.Worksheets",
        variables_script="GP.GetWorkbook.Variables",
    ) as client:
        wb = Workbook(client, "Orders")
        assert len(wb) == 2
        assert wb.variable_values == {"customer": "eBikes.com"}
        assert wb["Sheet One"].name == "Sheet One"
        assert wb[1].name == "Sheet Two"
        assert wb.Sheet_One.name == "Sheet One"

        refreshed = wb.refresh()
        assert set(refreshed.keys()) == {"Sheet One", "Sheet Two"}
        assert wb["Sheet One"][0].ColA == "val_Sheet One"
        assert wb["Sheet Two"][0].ColA == "val_Sheet Two"

        # Propagating scenario / site_group / filter_ref updates children without hidden refresh
        new_scenario = ScenarioRef("Plan", "Private")
        wb.scenario = new_scenario
        wb.site_group = "EMEA"
        wb.filter_ref = FilterRef("Top Parts", "Public")
        assert all(ws.scenario == new_scenario for ws in wb)
        assert all(ws.site_group == "EMEA" for ws in wb)
        assert all(ws.filter_ref == FilterRef("Top Parts", "Public") for ws in wb)


def test_worksheet_and_workbook_local_mutations_properties_and_error_guards() -> None:
    # Cell non-date formatted_value and repr
    num_cell = Cell("42", "Quantity", "Qty", "Quantity", True)
    assert num_cell.formatted_value() == "42"
    assert "Cell(" in repr(num_cell)
    with pytest.raises(MaestroDataError):
        WorksheetColumn.from_api_dict({})

    col = WorksheetColumn.from_api_dict(
        {"Id": "Part", "Header": "Part", "DataType": "String", "IsEditable": True}
    )
    row = WorksheetRow(["P1"], (col,))
    assert row[0:1] == ["P1"]
    assert row == ["P1"]
    assert (row == 999) is False
    assert "P1" in repr(row)
    row[0] = "P2"
    assert row[0] == "P2"
    with pytest.raises(KeyError):
        row["NoSuch"] = "x"

    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url).endswith("/integration/V1/data/workbook"):
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": "SheetA",
                            "QueryHandle": {"QueryID": "#qa1"},
                            "TotalRowCount": 2,
                            "Columns": [
                                {
                                    "Id": "Part",
                                    "Header": "Part",
                                    "DataType": "String",
                                    "IsEditable": True,
                                }
                            ],
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"Rows": [{"Values": ["P1"]}, {"Values": ["P2"]}]})

    with _make_client(ok_handler, max_connections=1) as client:
        with pytest.raises(MaestroDataError):
            Worksheet(client, "Wbk", "")

        ws_unloaded = Worksheet(client, "Wbk", "SheetA")
        assert bool(ws_unloaded) is False
        with pytest.raises(MaestroDataError, match="no column schema"):
            ws_unloaded.append(["P1"])

        ws = Worksheet(client, "Wbk", "SheetA", refresh=True)
        assert ws.client is client
        assert ws.workbook.name == "Wbk"
        assert ws.total_row_count == 2
        assert bool(ws) is True
        assert len(ws.rows) == 2
        assert len(ws[0:1]) == 1
        assert "SheetA" in repr(ws)

        ws.filter_expression = 'Part = "P1"'
        assert ws.filter_expression == 'Part = "P1"'
        ws.variable_values = {"k": "v"}
        assert ws.variable_values == {"k": "v"}

        ws.append(["P3"])
        ws.extend([["P4"]])
        ws[0] = ["P1_edit"]
        del ws[1]
        assert [r.Part for r in ws] == ["P1_edit", "P3", "P4"]

        other_col = WorksheetColumn("Other", "Other", "String", True)
        with pytest.raises(MaestroDataError, match="do not match"):
            ws.append(WorksheetRow(["X"], (other_col,)))

        with pytest.raises(MaestroDataError):
            ws.refresh(page_size=0)
        with pytest.raises(MaestroDataError):
            ws.upload([["P1"]], chunk_size=0)
        with pytest.raises(MaestroDataError):
            ws.upload([["P1"]], max_error_rows=-1)
        with pytest.raises(MaestroDataError, match="does not match"):
            ws.upload([["P1", "ExtraCol"]])

        # Single-worksheet Workbook path & container protocol
        wb = Workbook(client, "Wbk", worksheet_names=["SheetA"], refresh=True)
        assert wb.workbook.name == "Wbk"
        assert wb.name == "Wbk"
        assert len(wb.worksheets) == 1
        assert "SheetA" in wb
        assert wb[0] in wb
        assert "Wbk" in repr(wb)
        with pytest.raises(KeyError):
            _ = wb["Missing"]
        with pytest.raises(AttributeError):
            _ = wb.Missing
        with pytest.raises(MaestroConfigError):
            Workbook(client, "Wbk", worksheet_names=[])

    # Malformed workbook init & page responses
    for bad_body in (
        {},
        {"Worksheets": [{"Name": "Other"}]},
        {"Worksheets": [{"Name": "SheetA", "TotalRowCount": -1}]},
        {"Worksheets": [{"Name": "SheetA", "TotalRowCount": 1}]},
    ):
        with _make_client(lambda _req, b=bad_body: httpx.Response(200, json=b)) as c_bad:
            ws_bad = Worksheet(c_bad, "Wbk", "SheetA")
            with pytest.raises(MaestroDataError):
                ws_bad.refresh()

    # Upload max_error_rows exceeded
    def partial_upload(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "Success": True,
                "Worksheets": [{"WorksheetName": "SheetA", "ErrorRowCount": 2}],
            },
        )

    with _make_client(partial_upload) as c_part:
        ws_part = Worksheet(c_part, "Wbk", "SheetA")
        with pytest.raises(MaestroDataError, match="error row"):
            ws_part.upload([["P1"]], max_error_rows=1)

    # Helper script empty / invalid JSON discovery errors
    with (
        _make_client(
            lambda _req: httpx.Response(200, json={"Console": "", "Value": ""}),
            worksheets_script="GP.GetWorkbook.Worksheets",
        ) as c_empty,
        pytest.raises(MaestroDataError, match="no worksheet names"),
    ):
        Workbook(c_empty, "Wbk")

    with (
        _make_client(
            lambda _req: httpx.Response(200, json={"Console": "", "Value": "{not-valid-json"}),
            worksheets_script="GP.GetWorkbook.Worksheets",
            variables_script="GP.GetWorkbook.Variables",
        ) as c_bad_var,
        pytest.raises(MaestroDataError, match="invalid variable JSON"),
    ):
        Workbook(c_bad_var, "Wbk")


def test_cell_worksheet_row_and_upload_normalize_none_to_empty_string() -> None:
    """Issue #35: None values normalize to '' rather than literal 'None'."""
    cell = Cell(value=None, datatype="String", column_id="Note", header="Note", is_editable=True)
    assert cell.value == ""
    cell.value = "Updated"
    cell.value = None
    assert cell.value == ""

    cols = (
        WorksheetColumn(id="Part", header="Part", datatype="String", is_editable=False),
        WorksheetColumn(id="Note", header="Note", datatype="String", is_editable=True),
    )
    row = WorksheetRow(["P1", None], cols)
    assert row["Note"] == ""
    assert row.to_list() == ["P1", ""]
    row["Note"] = "Filled"
    row["Note"] = None
    assert row["Note"] == ""
    row[1] = "Filled2"
    row[1] = None
    assert row[1] == ""

    sent_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(request.read().decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "Success": True,
                "Worksheets": [
                    {
                        "WorksheetName": "SheetA",
                        "ImportedRowCount": 1,
                        "InsertedRowCount": 1,
                        "ErrorRowCount": 0,
                        "Errors": [],
                    }
                ],
            },
        )

    with _make_client(handler) as client:
        ws = Worksheet(client, "Wbk", "SheetA")
        ws.upload([["P1", None]])

    assert sent_payloads[0]["Rows"] == [{"Values": ["P1", ""]}]


def test_worksheet_refresh_cancels_query_on_mid_pagination_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Issue #36: Worksheet.refresh() cancels open QueryID on mid-pagination failure."""
    deleted_urls: list[str] = []
    delete_status = 204

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": "SheetA",
                            "QueryHandle": {"QueryID": "#qws_fail"},
                            "TotalRowCount": 4,
                            "Columns": [
                                {
                                    "Id": "Part",
                                    "Header": "Part",
                                    "DataType": "String",
                                    "IsEditable": False,
                                }
                            ],
                        }
                    ]
                },
            )
        if request.method == "DELETE":
            deleted_urls.append(str(request.url))
            return httpx.Response(delete_status, text="gone" if delete_status != 204 else "")
        if int(request.url.params["startRow"]) == 2:
            return httpx.Response(500, text="server failure")
        return httpx.Response(200, json={"Rows": [{"Values": ["P0"]}, {"Values": ["P1"]}]})

    with _make_client(handler) as client:
        ws = Worksheet(client, "Wbk", "SheetA")
        with pytest.raises(MaestroHTTPError) as exc_info:
            ws.refresh(page_size=2)

    assert exc_info.value.status_code == 500
    assert deleted_urls == [
        "https://maestro.example.com/rapidresponse/integration/V1/data/worksheet/qws_fail"
    ]

    # Cleanup DELETE failure never masks primary exception and logs DEBUG event
    deleted_urls.clear()
    delete_status = 404
    with (
        caplog.at_level(logging.DEBUG, logger="maestro.workbooks"),
        _make_client(handler) as client,
    ):
        ws = Worksheet(client, "Wbk", "SheetA")
        with pytest.raises(MaestroHTTPError) as exc_info2:
            ws.refresh(page_size=2)

    assert exc_info2.value.status_code == 500
    assert deleted_urls == [
        "https://maestro.example.com/rapidresponse/integration/V1/data/worksheet/qws_fail"
    ]
    assert any("worksheet_query_cancel_failed" in r.getMessage() for r in caplog.records)


def test_worksheet_upload_rejects_mismatched_worksheet_row_columns() -> None:
    """Issue #36: Worksheet.upload() validates WorksheetRow columns against loaded schema."""
    import_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal import_called
        if str(request.url).endswith("/integration/V1/data/workbook/import"):
            import_called = True
            return httpx.Response(200, json={"Success": True, "Worksheets": [{}]})
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": "SheetA",
                            "QueryHandle": {"QueryID": "#qa1"},
                            "TotalRowCount": 1,
                            "Columns": [
                                {
                                    "Id": "Part",
                                    "Header": "Part",
                                    "DataType": "String",
                                    "IsEditable": True,
                                }
                            ],
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"Rows": [{"Values": ["P1"]}]})

    with _make_client(handler) as client:
        ws = Worksheet(client, "Wbk", "SheetA", refresh=True)
        other_cols = (
            WorksheetColumn(id="Other", header="Other", datatype="String", is_editable=True),
            WorksheetColumn(id="Extra", header="Extra", datatype="String", is_editable=True),
        )
        mismatched = WorksheetRow(["X", "Y"], other_cols)
        with pytest.raises(MaestroDataError, match="do not match"):
            ws.upload([mismatched])

    assert import_called is False


def test_workbook_discovery_handles_commas_json_arrays_and_rejects_duplicates() -> None:
    """Issue #40: CSV worksheet parsing, bracketed JSON variable arrays, and duplicate guard."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/integration/V1/script/Public/GP.GetWorkbook.Worksheets" in url:
            return httpx.Response(
                200,
                json={
                    "Console": "",
                    "Value": '"Supply, Demand & Inventory", "Planner\'s View", \'Legacy Sheet\'',
                },
            )
        if "/integration/V1/script/Public/GP.GetWorkbook.Variables" in url:
            return httpx.Response(
                200,
                json={
                    "Console": "",
                    "Value": (
                        '[{"name": "customer", "defaultValue": "eBikes.com"}, '
                        '{"name": "horizon", "defaultValue": 12}]'
                    ),
                },
            )
        return httpx.Response(200, json={})

    with _make_client(
        handler,
        worksheets_script="GP.GetWorkbook.Worksheets",
        variables_script="GP.GetWorkbook.Variables",
    ) as client:
        wb = Workbook(client, "Orders")
        assert [ws.name for ws in wb] == [
            "Supply, Demand & Inventory",
            "Planner's View",
            "Legacy Sheet",
        ]
        assert wb.variable_values == {"customer": "eBikes.com", "horizon": 12}

        with pytest.raises(MaestroConfigError, match="Duplicate worksheet"):
            Workbook(client, "Orders", worksheet_names=["SheetA", "SheetB", "SheetA"])


def test_cell_formatted_value_supports_custom_date_format_and_wider_years() -> None:
    """Issue #40: configurable date_format, 4-digit years, and invalid calendar date safety."""
    fixed_today = datetime.date(2026, 3, 9)

    assert (
        Cell("2150-06-15", "Date", "Due", "Due", True).formatted_value(
            today=fixed_today, date_format="%Y-%m-%d"
        )
        == "2150-06-15"
    )
    assert (
        Cell("9999-12-31", "Date", "Due", "Due", True).formatted_value(
            today=fixed_today, date_format="%Y-%m-%d"
        )
        == "9999-12-31"
    )
    assert (
        Cell("2026-03-09", "Date", "Due", "Due", True).formatted_value(
            today=fixed_today, date_format="%m-%d-%y"
        )
        == "03-09-26"
    )
    assert (
        Cell("Future", "Date", "Due", "Due", True).formatted_value(
            today=fixed_today, date_format="%Y-%m-%d"
        )
        == "2099-12-31"
    )
    assert (
        Cell("Past", "Date", "Due", "Due", True).formatted_value(
            today=fixed_today, date_format="%Y-%m-%d"
        )
        == "1970-01-01"
    )
    assert (
        Cell("Today", "Date", "Due", "Due", True).formatted_value(
            today=fixed_today, date_format="%Y-%m-%d"
        )
        == "2026-03-09"
    )
    # Invalid calendar date passes through untouched rather than crashing
    assert (
        Cell("2026-02-30", "Date", "Due", "Due", True).formatted_value(
            today=fixed_today, date_format="%d-%m-%y"
        )
        == "2026-02-30"
    )
