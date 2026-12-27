"""Unit tests for O(N)-indexed DataModel, TableSchema, ColumnSchema, and loaders."""

from __future__ import annotations

import json
import logging
import pathlib
import threading
import time

import httpx
import pytest

from maestro.auth import BasicAuth
from maestro.client import MaestroClient, MaestroConfig
from maestro.data_model import ColumnSchema, DataModel, TableSchema
from maestro.exceptions import MaestroHTTPError, MaestroModelError
from maestro.models import TableRef, WorkbookRef


def _write_synthetic_tsv(root: pathlib.Path, *, cyclic: bool = False) -> pathlib.Path:
    tables_tsv = (
        "\ufeffTable\tNamespace\tType\tKeyed\tIdentification Fields\n"
        "Site\tMfg\tInput\tY\tMfg::Value\n"
        "Part\tMfg\tInput\tY\tMfg::Name,Mfg::Site\n"
        "PartCustomer\tMfg\tInput\tY\tMfg::Part,Mfg::Customer\n"
        "AuditLog\tSystem\tInput\tN\t\n"
    )
    fields_rows = [
        "\ufeffTable\tNamespace\t\tField\tFieldNameSpace\tKey\tType\tCalculated\t"
        "Default Value\treferencedTable\tRelated Namespace\tCorresponding Field\t"
        "Corresponding Namespace",
        "Site\tMfg\t\tValue\tMfg\tY\tString\tInput\t\t\t\t\t",
        "Part\tMfg\t\tName\tMfg\tY\tString\tInput\t\t\t\t\t",
        "Part\tMfg\t\tSite\tMfg\tY\tReference\tInput\t\tSite\tMfg\tParts\tMfg",
        "Part\tMfg\t\tDescription\tMfg\tN\tString\tInput\t\t\t\t\t",
        "PartCustomer\tMfg\t\tPart\tCustom\tY\tReference\tInput\t\tPart\tMfg\tCustomers\tMfg",
        "PartCustomer\tMfg\t\tCustomer\tMfg\tY\tString\tInput\t\t\t\t\t",
        "AuditLog\tSystem\t\tId\tSystem\tY\tString\tInput\t\t\t\t\t",
    ]
    if cyclic:
        fields_rows.append(
            "Part\tMfg\t\tParentPart\tMfg\tY\tReference\tInput\t\tPart\tMfg\tChildParts\tMfg"
        )
    (root / "Tables.tab").write_text(tables_tsv, encoding="utf-8")
    (root / "Fields.tab").write_text("\n".join(fields_rows) + "\n", encoding="utf-8")
    return root


def test_from_package_loads_real_maestro_snapshot() -> None:
    dm = DataModel.from_package()

    assert len(dm) > 100
    assert "Mfg::Part" in dm
    assert TableRef("Mfg", "PartCustomer") in dm
    assert "Mfg::IndependentDemand" in dm
    # System namespace is excluded by default
    assert all(table.ref.namespace != "System" for table in dm.tables)

    part = dm.get_table("Mfg::Part")
    assert isinstance(part, TableSchema)
    assert part.is_keyed is True
    assert "Name" in part.key_fields
    assert part.get_field("Name").datatype == "String"

    # Deep multi-hop reference validation & resolution against real snapshot
    assert dm.validate_field("Mfg::PartCustomer", "Part.Site.Value") is True
    assert dm.validate_field("Mfg::IndependentDemand", "Order.Type.ControlSet.Value") is True
    assert dm.validate_field("Mfg::Part", "NonExistent.Field") is False
    assert dm.validate_field("Mfg::Part", "Name.Site") is False

    nested = dm.get_field("Mfg::PartCustomer", "Part.Site.Value")
    assert nested.name == "Part.Site.Value"
    assert nested.datatype == "String"
    assert nested.is_key is True
    assert nested.field_namespace == "Mfg"


def test_from_directory_parses_bom_blank_column_and_resolves_references(
    tmp_path: pathlib.Path,
) -> None:
    _write_synthetic_tsv(tmp_path)
    dm = DataModel.from_directory(tmp_path)

    assert len(dm) == 3  # System::AuditLog excluded
    assert "System::AuditLog" not in dm
    assert "Mfg::PartCustomer" in dm

    # Root field_namespace ('Custom') is preserved on resolved nested reference
    col = dm.get_field("Mfg::PartCustomer", "Part.Site.Value")
    assert col == ColumnSchema(
        name="Part.Site.Value",
        datatype="String",
        is_key=True,
        field_namespace="Custom",
    )
    assert col.to_dict()["name"] == "Part.Site.Value"
    assert col.to_dict()["is_key"] is True

    # Invalid intermediate segment must not flip back to True
    assert dm.validate_field("Mfg::PartCustomer", "Missing.Site.Value") is False
    assert dm.validate_field("Mfg::PartCustomer", "Part.Description.Value") is False

    with pytest.raises(MaestroModelError):
        dm.get_table("Mfg::DoesNotExist")
    with pytest.raises(MaestroModelError):
        dm.get_field("Mfg::Part", "NoSuchField")


def test_from_directory_fails_loudly_on_missing_or_invalid_files(
    tmp_path: pathlib.Path,
) -> None:
    with pytest.raises(MaestroModelError):
        DataModel.from_directory(tmp_path / "missing_dir")

    (tmp_path / "Tables.tab").write_text("WrongCol\nval\n", encoding="utf-8")
    with pytest.raises(MaestroModelError):
        DataModel.from_directory(tmp_path)


def test_explode_reference_field_and_cycle_protection(tmp_path: pathlib.Path) -> None:
    _write_synthetic_tsv(tmp_path)
    dm = DataModel.from_directory(tmp_path)

    pc = dm.get_table("Mfg::PartCustomer")
    part_ref_col = pc.get_field("Part")
    exploded = dm.explode_reference_field("Mfg::PartCustomer", part_ref_col)
    assert [c.name for c in exploded] == ["Part.Name", "Part.Site.Value"]
    assert all(c.field_namespace == "Custom" for c in exploded)
    assert all(c.is_key for c in exploded)

    # Non-reference column returns itself unchanged
    name_col = dm.get_table("Mfg::Part").get_field("Name")
    assert dm.explode_reference_field("Mfg::Part", name_col) == (name_col,)

    # Self-referential key cycle fails loudly instead of RecursionError
    cyclic_dir = tmp_path / "cyclic"
    cyclic_dir.mkdir()
    _write_synthetic_tsv(cyclic_dir, cyclic=True)
    dm_cyclic = DataModel.from_directory(cyclic_dir)
    parent_part_col = dm_cyclic.get_table("Mfg::Part").get_field("ParentPart")
    with pytest.raises(MaestroModelError, match="Cyclic reference"):
        dm_cyclic.explode_reference_field("Mfg::Part", parent_part_col)


def test_from_workbook_supports_custom_name_pagination_and_excludes_system() -> None:
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.method == "POST" and str(request.url).endswith("/integration/V1/data/workbook"):
            payload = json.loads(request.read().decode("utf-8"))
            wb_params = payload["WorkbookParameters"]
            assert wb_params["Workbook"]["Name"] == "CustomHelperWbk"
            if "DataModel_Tables" in wb_params["WorksheetNames"]:
                return httpx.Response(
                    200,
                    json={
                        "Worksheets": [
                            {
                                "Name": "DataModel_Tables",
                                "QueryHandle": {"QueryID": "#QTAB1"},
                                "TotalRowCount": 3,
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": "DataModel_Fields",
                            "QueryHandle": {"QueryID": "#QFLD1"},
                            "TotalRowCount": 3,
                        }
                    ]
                },
            )

        assert request.method == "GET"
        params = dict(request.url.params)
        assert params["workbookName"] == "CustomHelperWbk"
        assert params["workbookScope"] == "Public"
        start = int(params["startRow"])

        if params["worksheetName"] == "DataModel_Tables":
            assert params["queryId"] == "QTAB1"
            all_rows = [
                {"Values": ["Site", "Mfg", "Input", "Y", "Mfg::Value"]},
                {"Values": ["Part", "Mfg", "Input", "Y", "Mfg::Name,Mfg::Site"]},
                {"Values": ["Audit", "System", "Input", "N", ""]},
            ]
            return httpx.Response(200, json={"Rows": all_rows[start : start + 2]})

        assert params["worksheetName"] == "DataModel_Fields"
        assert params["queryId"] == "QFLD1"
        all_field_rows = [
            {"Values": ["Site", "Mfg", "Value", "String", "Y", "", "", "", "Mfg"]},
            {"Values": ["Part", "Mfg", "Name", "String", "Y", "", "", "", "Mfg"]},
            {"Values": ["Part", "Mfg", "Site", "Reference", "Y", "Site", "", "Mfg::Site", "Mfg"]},
        ]
        return httpx.Response(200, json={"Rows": all_field_rows[start : start + 2]})

    cfg = MaestroConfig(base_url="https://maestro.example.com", auth=BasicAuth("u", "p"))
    with MaestroClient(cfg, transport=httpx.MockTransport(handler)) as client:
        dm = DataModel.from_workbook(
            client,
            workbook=WorkbookRef(name="CustomHelperWbk", scope="Public"),
            page_size=2,
        )

    assert len(dm) == 2
    assert "Mfg::Part" in dm
    assert "System::Audit" not in dm
    assert dm.validate_field("Mfg::Part", "Site.Value") is True
    # 2 POSTs + 2 pages for Tables (3 rows / 2) + 2 pages for Fields (3 rows / 2) = 6 calls
    assert len(seen_requests) == 6


def test_from_workbook_maps_reordered_columns_by_id_and_reconciles_key_is_optional() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            payload = json.loads(request.read().decode("utf-8"))
            ws_name = payload["WorkbookParameters"]["WorksheetNames"][0]
            if ws_name == "DataModel_Tables":
                return httpx.Response(
                    200,
                    json={
                        "Worksheets": [
                            {
                                "Name": "DataModel_Tables",
                                "QueryHandle": {"QueryID": "#QT1"},
                                "TotalRowCount": 2,
                                # Intentionally reversed / reordered columns
                                "Columns": [
                                    {"Id": "IdentificationFields"},
                                    {"Id": "KeyIsOptional"},
                                    {"Id": "Type"},
                                    {"Id": "Namespace"},
                                    {"Id": "Name"},
                                ],
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": "DataModel_Fields",
                            "QueryHandle": {"QueryID": "#QF1"},
                            "TotalRowCount": 2,
                            "Columns": [
                                {"Id": "FieldNameSpace"},
                                {"Id": "RelatedTableName2"},
                                {"Id": "RelatedTableName"},
                                {"Id": "IsKey"},
                                {"Id": "Type"},
                                {"Id": "Name"},
                                {"Id": "Namespace"},
                                {"Id": "Table"},
                            ],
                        }
                    ]
                },
            )

        params = dict(request.url.params)
        if params["worksheetName"] == "DataModel_Tables":
            return httpx.Response(
                200,
                json={
                    "Rows": [
                        {"Values": ["", "Y", "Input", "Mfg", "Part"]},
                        {"Values": ["Part,Location,Quantity", "Y", "Input", "Mfg", "OnHand"]},
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "Rows": [
                    {"Values": ["Mfg", "", "", "Y", "String", "Name", "Mfg", "Part"]},
                    {"Values": ["Mfg", "", "", "N", "Quantity", "Quantity", "Mfg", "OnHand"]},
                ]
            },
        )

    cfg = MaestroConfig(base_url="https://maestro.example.com", auth=BasicAuth("u", "p"))
    with MaestroClient(cfg, transport=httpx.MockTransport(handler)) as client:
        dm = DataModel.from_workbook(client, workbook="KXSHelperREST")

    part = dm.get_table("Mfg::Part")
    on_hand = dm.get_table("Mfg::OnHand")
    assert part.has_keys is True
    assert part.is_keyed is True
    assert on_hand.has_keys is False
    assert on_hand.is_keyed is False
    assert on_hand.identification_fields == ("Part", "Location", "Quantity")


def test_from_workbook_pages_each_query_sequentially_and_fetches_worksheets_concurrently() -> None:
    lock = threading.Lock()
    observed_starts: list[int] = []
    total_tables = 6

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            payload = json.loads(request.read().decode("utf-8"))
            ws_name = payload["WorkbookParameters"]["WorksheetNames"][0]
            count = total_tables if ws_name == "DataModel_Tables" else 0
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": ws_name,
                            "QueryHandle": {"QueryID": f"#Q_{ws_name}"},
                            "TotalRowCount": count,
                        }
                    ]
                },
            )

        params = dict(request.url.params)
        start = int(params["startRow"])
        with lock:
            observed_starts.append(start)
        time.sleep(0.005)
        return httpx.Response(
            200,
            json={
                "Rows": [
                    {"Values": [f"Table_{start}", "Mfg", "Input", "N", ""]},
                ]
            },
        )

    cfg = MaestroConfig(
        base_url="https://maestro.example.com",
        auth=BasicAuth("u", "p"),
        max_connections=4,
    )
    with MaestroClient(cfg, transport=httpx.MockTransport(handler)) as client:
        dm = DataModel.from_workbook(client, page_size=1)

    assert [t.ref.name for t in dm.tables] == [f"Table_{i}" for i in range(total_tables)]
    # Within a single worksheet queryId, pages must be fetched strictly in ascending order
    assert observed_starts == list(range(total_tables))


def test_to_directory_round_trips_full_schema_and_references(tmp_path: pathlib.Path) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    _write_synthetic_tsv(src_dir)
    original = DataModel.from_directory(src_dir)

    export_dir = tmp_path / "cached_snapshot"
    written_dir = original.to_directory(export_dir)
    assert written_dir == export_dir
    assert (export_dir / "Tables.tab").is_file()
    assert (export_dir / "Fields.tab").is_file()

    reloaded = DataModel.from_directory(export_dir)
    assert len(reloaded) == len(original)
    assert reloaded.tables == original.tables
    assert reloaded.get_field("Mfg::PartCustomer", "Part.Site.Value") == original.get_field(
        "Mfg::PartCustomer", "Part.Site.Value"
    )
    assert reloaded.explode_reference_field(
        "Mfg::PartCustomer", reloaded.get_table("Mfg::PartCustomer").get_field("Part")
    ) == original.explode_reference_field(
        "Mfg::PartCustomer", original.get_table("Mfg::PartCustomer").get_field("Part")
    )


@pytest.mark.parametrize(
    "bad_init_body",
    [
        {},
        {"Worksheets": [{"Name": "OtherSheet"}]},
        {"Worksheets": [{"Name": "DataModel_Tables"}]},
        {
            "Worksheets": [
                {
                    "Name": "DataModel_Tables",
                    "QueryHandle": {"QueryID": "#Q1"},
                    "TotalRowCount": -1,
                }
            ]
        },
    ],
)
def test_from_workbook_raises_model_error_on_malformed_responses(
    bad_init_body: dict[str, object],
) -> None:
    cfg = MaestroConfig(base_url="https://maestro.example.com", auth=BasicAuth("u", "p"))
    with (
        MaestroClient(
            cfg,
            transport=httpx.MockTransport(lambda _req: httpx.Response(200, json=bad_init_body)),
        ) as client,
        pytest.raises(MaestroModelError),
    ):
        DataModel.from_workbook(client)


def test_explode_reference_field_deep_five_column_forecast_detail() -> None:
    """Parity with legacy DataTableTests.test_data_table_explode_col_multi_key."""
    dm = DataModel.from_package()
    fd = dm.get_table("Mfg::ForecastDetail")
    header_col = fd.get_field("Header")
    exploded = dm.explode_reference_field("Mfg::ForecastDetail", header_col)
    names = [c.name for c in exploded]
    assert names == [
        "Header.Category.Value",
        "Header.PartCustomer.Customer.Id",
        "Header.PartCustomer.Customer.Site.Value",
        "Header.PartCustomer.Part.Name",
        "Header.PartCustomer.Part.Site.Value",
    ]
    assert all(c.is_key for c in exploded)


def test_from_workbook_single_connection_fallback_and_missing_column_ids() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            payload = json.loads(request.read().decode("utf-8"))
            ws_name = payload["WorkbookParameters"]["WorksheetNames"][0]
            cols = (
                [{"Id": "Name"}, {"Id": "Namespace"}, {"Id": "Type"}]
                if ws_name == "DataModel_Tables"
                else [
                    {"Id": "Table"},
                    {"Id": "Namespace"},
                    {"Id": "Name"},
                    {"Id": "Type"},
                    {"Id": "IsKey"},
                ]
            )
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": ws_name,
                            "QueryHandle": {"QueryID": f"#q_{ws_name}"},
                            "TotalRowCount": 1 if ws_name == "DataModel_Tables" else 0,
                            "Columns": cols,
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"Rows": [{"Values": ["Part", "Mfg", "Input"]}]})

    cfg = MaestroConfig(
        base_url="https://maestro.example.com",
        auth=BasicAuth("u", "p"),
        max_connections=1,
    )
    with MaestroClient(cfg, transport=httpx.MockTransport(handler)) as client:
        dm = DataModel.from_workbook(client)
    assert "Mfg::Part" in dm

    # Missing required column ID fails loudly
    def bad_cols_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read().decode("utf-8"))
        ws_name = payload["WorkbookParameters"]["WorksheetNames"][0]
        return httpx.Response(
            200,
            json={
                "Worksheets": [
                    {
                        "Name": ws_name,
                        "QueryHandle": {"QueryID": f"#q_{ws_name}"},
                        "TotalRowCount": 0,
                        "Columns": [{"Id": "OnlyOne"}],
                    }
                ]
            },
        )

    with (
        MaestroClient(cfg, transport=httpx.MockTransport(bad_cols_handler)) as client2,
        pytest.raises(MaestroModelError, match="missing required column IDs"),
    ):
        DataModel.from_workbook(client2)


def test_from_workbook_cancels_query_handle_on_mid_pagination_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Issue #36: DataModel.from_workbook() cancels open QueryID on mid-pagination failure."""
    deleted_urls: list[str] = []
    delete_status = 204

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            payload = json.loads(request.read().decode("utf-8"))
            ws_name = payload["WorkbookParameters"]["WorksheetNames"][0]
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": ws_name,
                            "QueryHandle": {"QueryID": f"#q_{ws_name}"},
                            "TotalRowCount": 4,
                            "Columns": [
                                {"Id": "Name"},
                                {"Id": "Namespace"},
                                {"Id": "Type"},
                            ],
                        }
                    ]
                },
            )
        if request.method == "DELETE":
            deleted_urls.append(str(request.url))
            return httpx.Response(delete_status, text="gone" if delete_status != 204 else "")
        if int(request.url.params["startRow"]) == 2:
            return httpx.Response(503, text="service busy")
        return httpx.Response(
            200,
            json={
                "Rows": [{"Values": ["Part", "Mfg", "Input"]}, {"Values": ["Site", "Mfg", "Input"]}]
            },
        )

    cfg = MaestroConfig(
        base_url="https://maestro.example.com",
        auth=BasicAuth("u", "p"),
        max_connections=1,
    )
    with (
        MaestroClient(cfg, transport=httpx.MockTransport(handler)) as client,
        pytest.raises(MaestroHTTPError) as exc_info,
    ):
        DataModel.from_workbook(client, page_size=2)

    assert exc_info.value.status_code == 503
    assert deleted_urls == [
        "https://maestro.example.com/integration/V1/data/worksheet/q_DataModel_Tables"
    ]

    # Failed DELETE never masks primary error and logs DEBUG event
    deleted_urls.clear()
    delete_status = 404
    with (
        caplog.at_level(logging.DEBUG, logger="maestro.data_model"),
        MaestroClient(cfg, transport=httpx.MockTransport(handler)) as client,
        pytest.raises(MaestroHTTPError) as exc_info2,
    ):
        DataModel.from_workbook(client, page_size=2)

    assert exc_info2.value.status_code == 503
    assert deleted_urls == [
        "https://maestro.example.com/integration/V1/data/worksheet/q_DataModel_Tables"
    ]
    assert any("helper_worksheet_cancel_failed" in r.getMessage() for r in caplog.records)


def test_datamodel_discovery_helpers_namespaces_find_tables_and_references_to(
    tmp_path: pathlib.Path,
) -> None:
    """Issue #43: namespaces, find_tables(), and references_to() discovery helpers."""
    _write_synthetic_tsv(tmp_path)
    dm = DataModel.from_directory(tmp_path, excluded_namespaces=())

    assert dm.namespaces == ("Mfg", "System")
    assert [t.name for t in dm.find_tables()] == [
        "Mfg::Part",
        "Mfg::PartCustomer",
        "Mfg::Site",
        "System::AuditLog",
    ]
    assert [t.name for t in dm.find_tables(namespace="Mfg")] == [
        "Mfg::Part",
        "Mfg::PartCustomer",
        "Mfg::Site",
    ]
    assert [t.name for t in dm.find_tables(namespace="Mfg", search="part")] == [
        "Mfg::Part",
        "Mfg::PartCustomer",
    ]
    assert dm.find_tables(namespace="DoesNotExist") == ()

    refs_to_site = dm.references_to("Mfg::Site")
    assert [(t.name, col.name) for t, col in refs_to_site] == [
        ("Mfg::Part", "Site"),
    ]
    refs_to_part = dm.references_to("Mfg::Part")
    assert [(t.name, col.name) for t, col in refs_to_part] == [
        ("Mfg::PartCustomer", "Part"),
    ]
    with pytest.raises(MaestroModelError):
        dm.references_to("Mfg::DoesNotExist")


def test_from_package_caches_by_default_and_supports_cache_false() -> None:
    """Issue #43: DataModel.from_package() caches default loads unless cache=False."""
    first = DataModel.from_package()
    second = DataModel.from_package()
    assert first is second

    uncached = DataModel.from_package(cache=False)
    assert uncached is not first
    assert len(uncached) == len(first)
