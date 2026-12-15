"""Unit tests for O(N)-indexed DataModel, TableSchema, ColumnSchema, and loaders."""

from __future__ import annotations

import json
import pathlib

import httpx
import pytest

from maestro.auth import BasicAuth
from maestro.client import MaestroClient, MaestroConfig
from maestro.data_model import ColumnSchema, DataModel, TableSchema
from maestro.exceptions import MaestroModelError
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
        assert params["Scope"] == "Public"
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
