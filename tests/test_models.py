"""Unit tests for core maestro domain models and serializers."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from maestro.exceptions import MaestroDataError
from maestro.models import (
    ALL_PARTS_FILTER,
    ALL_SITES,
    ENTERPRISE_DATA_SCENARIO,
    VALID_SCOPES,
    BulkOperationResult,
    FilterRef,
    ScenarioRef,
    ScriptResult,
    TableRef,
    WorkbookRef,
    WorksheetImportResult,
    normalize_handle_id,
)


def test_constants_and_default_refs() -> None:
    assert frozenset({"Public", "Private"}) == VALID_SCOPES
    assert ALL_SITES == "All Sites"
    assert ScenarioRef(name="Enterprise Data", scope="Public") == ENTERPRISE_DATA_SCENARIO
    assert FilterRef(name="All Parts", scope="Public") == ALL_PARTS_FILTER


@pytest.mark.parametrize("ref_cls", [ScenarioRef, FilterRef, WorkbookRef])
def test_scoped_refs_round_trip_and_immutability(
    ref_cls: type[ScenarioRef | FilterRef | WorkbookRef],
) -> None:
    ref = ref_cls(name="Integration", scope="Private")
    assert ref.to_api_dict() == {"Name": "Integration", "Scope": "Private"}
    assert ref_cls.from_api_dict({"Name": "Integration", "Scope": "Private"}) == ref

    default_ref = ref_cls(name="Default")
    assert default_ref.scope == "Public"

    with pytest.raises(FrozenInstanceError):
        default_ref.name = "Mutated"  # type: ignore[misc]


@pytest.mark.parametrize("ref_cls", [ScenarioRef, FilterRef, WorkbookRef])
@pytest.mark.parametrize(
    ("name", "scope"),
    [
        ("", "Public"),
        ("   ", "Public"),
        ("Valid", "Shared"),
        ("Valid", ""),
    ],
)
def test_scoped_refs_reject_invalid_inputs(
    ref_cls: type[ScenarioRef | FilterRef | WorkbookRef],
    name: str,
    scope: Any,
) -> None:
    with pytest.raises(MaestroDataError):
        ref_cls(name=name, scope=scope)


@pytest.mark.parametrize("ref_cls", [ScenarioRef, FilterRef, WorkbookRef])
def test_scoped_ref_from_api_dict_fails_loudly_on_bad_payload(
    ref_cls: type[ScenarioRef | FilterRef | WorkbookRef],
) -> None:
    with pytest.raises(MaestroDataError):
        ref_cls.from_api_dict({"Name": "OnlyName"})
    with pytest.raises(MaestroDataError):
        ref_cls.from_api_dict({"Name": 123, "Scope": "Public"})


def test_table_ref_parse_and_serialization() -> None:
    ref = TableRef.parse("Mfg::Part")
    assert ref == TableRef(namespace="Mfg", name="Part")
    assert ref.qualified_name == "Mfg::Part"
    assert str(ref) == "Mfg::Part"
    assert ref.to_api_dict() == {"Namespace": "Mfg", "Name": "Part"}
    assert TableRef.from_api_dict({"Namespace": "Mfg", "Name": "Part"}) == ref


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "Part",
        "Mfg::",
        "::Part",
        "Mfg::Part::Extra",
        "  ::Part",
        "Mfg::  ",
    ],
)
def test_table_ref_parse_rejects_malformed_strings(raw: str) -> None:
    with pytest.raises(MaestroDataError):
        TableRef.parse(raw)


def test_table_ref_rejects_empty_fields() -> None:
    with pytest.raises(MaestroDataError):
        TableRef(namespace="", name="Part")
    with pytest.raises(MaestroDataError):
        TableRef(namespace="Mfg", name="   ")
    with pytest.raises(MaestroDataError):
        TableRef.from_api_dict({"Namespace": "Mfg"})


def test_bulk_operation_result_from_wrapped_and_unwrapped_payloads() -> None:
    inner = {
        "Status": "Success",
        "InsertedRowCount": 2,
        "ModifiedRowCount": 3,
        "DeleteRowCount": 1,
        "ErrorRowCount": 0,
        "UnchangedRowCount": 4,
    }
    res_wrapped = BulkOperationResult.from_api_dict({"Results": inner})
    res_direct = BulkOperationResult.from_api_dict(inner)

    assert res_wrapped == res_direct
    assert res_wrapped.is_success is True
    assert res_wrapped.inserted == 2
    assert res_wrapped.modified == 3
    assert res_wrapped.deleted == 1
    assert res_wrapped.errors == 0
    assert res_wrapped.unchanged == 4

    failed = BulkOperationResult.from_api_dict({"Status": "Failure", "ErrorRowCount": 5})
    assert failed.is_success is False
    assert failed.errors == 5


def test_bulk_operation_result_fails_loudly_on_missing_status_or_bad_count() -> None:
    with pytest.raises(MaestroDataError):
        BulkOperationResult.from_api_dict({})
    with pytest.raises(MaestroDataError):
        BulkOperationResult.from_api_dict({"Status": "Success", "InsertedRowCount": "not-an-int"})
    with pytest.raises(MaestroDataError):
        BulkOperationResult.from_api_dict({"Results": "not-a-mapping"})


def test_worksheet_import_result_parsing() -> None:
    payload = {
        "Success": True,
        "Worksheets": [
            {
                "Status": "Success",
                "ImportedRowCount": 10,
                "InsertedRowCount": 6,
                "ModifiedRowCount": 4,
                "DeleteRowCount": 0,
                "ErrorRowCount": 0,
                "UnchangedRowCount": 0,
                "Errors": [],
            }
        ],
    }
    result = WorksheetImportResult.from_api_dict(payload)
    assert result.success is True
    assert result.status == "Success"
    assert result.imported == 10
    assert result.inserted == 6
    assert result.modified == 4
    assert result.deleted == 0
    assert result.error_count == 0
    assert result.unchanged == 0
    assert result.errors == ()


def test_worksheet_import_result_handles_errors_and_rejects_malformed_payloads() -> None:
    payload = {
        "Success": False,
        "Worksheets": [
            {
                "Status": "Failure",
                "ErrorRowCount": 1,
                "Errors": [{"Code": "E1", "Message": "Bad date"}],
            }
        ],
    }
    result = WorksheetImportResult.from_api_dict(payload)
    assert result.success is False
    assert result.error_count == 1
    assert result.errors == ({"Code": "E1", "Message": "Bad date"},)

    # Official Maestro Web Services Guide (p.276) uses DeletedRowCount and omits Status
    official_payload = {
        "Success": True,
        "Worksheets": [
            {
                "WorksheetName": "Orders by Week",
                "ImportedRowCount": 3,
                "InsertedRowCount": 1,
                "ModifiedRowCount": 1,
                "DeletedRowCount": 1,
                "ErrorRowCount": 0,
                "Errors": [],
            }
        ],
    }
    official = WorksheetImportResult.from_api_dict(official_payload)
    assert official.success is True
    assert official.status == "Success"
    assert official.deleted == 1
    assert official.worksheet_name == "Orders by Week"

    with pytest.raises(MaestroDataError):
        WorksheetImportResult.from_api_dict({"Worksheets": []})
    with pytest.raises(MaestroDataError):
        WorksheetImportResult.from_api_dict({"Success": True, "Worksheets": []})


def test_script_result_parsing() -> None:
    res = ScriptResult.from_api_dict({"Console": "ok", "Value": "42"})
    assert res == ScriptResult(console="ok", value="42", status="Success")

    res_none = ScriptResult.from_api_dict({"Console": None, "Value": None})
    assert res_none == ScriptResult(console="", value=None, status="Success")

    with pytest.raises(MaestroDataError):
        ScriptResult.from_api_dict({"Console": 123, "Value": "ok"})


@pytest.mark.parametrize(
    ("raw_id", "expected"),
    [
        ("#abc-123", "abc-123"),
        ("abc-123", "abc-123"),
        ("  #xyz  ", "xyz"),
    ],
)
def test_normalize_handle_id_valid(raw_id: str, expected: str) -> None:
    assert normalize_handle_id(raw_id) == expected


@pytest.mark.parametrize("raw_id", ["", "   ", "#", "  #  "])
def test_normalize_handle_id_rejects_empty_values(raw_id: str) -> None:
    with pytest.raises(MaestroDataError):
        normalize_handle_id(raw_id)
