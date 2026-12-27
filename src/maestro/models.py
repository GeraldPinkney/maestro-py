"""Core immutable domain models and Maestro REST API payload helpers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Self, cast

from maestro.exceptions import MaestroDataError

Scope = Literal["Public", "Private"]
TableType = Literal["Input", "Calculated"]

SCOPE_PUBLIC: Scope = "Public"
SCOPE_PRIVATE: Scope = "Private"
VALID_SCOPES: frozenset[str] = frozenset({SCOPE_PUBLIC, SCOPE_PRIVATE})
VALID_TABLE_TYPES: frozenset[str] = frozenset({"Input", "Calculated"})

ALL_SITES = "All Sites"


def _require_non_empty_str(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MaestroDataError(f"{field_name} must be a non-empty string")
    return value


def _require_scope(value: Any, *, field_name: str = "scope") -> Scope:
    if not isinstance(value, str) or value not in VALID_SCOPES:
        valid = ", ".join(sorted(VALID_SCOPES))
        raise MaestroDataError(f"{field_name} must be one of {{{valid}}}, got {value!r}")
    return cast(Scope, value)


def _require_mapping(value: Any, *, context: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MaestroDataError(f"{context} must be a mapping, got {type(value).__name__}")
    return value


def _optional_int(payload: Mapping[str, Any], key: str, *, default: int = 0) -> int:
    raw = payload.get(key, default)
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise MaestroDataError(f"Expected integer for {key!r}, got {raw!r}")
    return raw


def _require_bool(payload: Mapping[str, Any], key: str) -> bool:
    if key not in payload or not isinstance(payload[key], bool):
        raise MaestroDataError(f"Expected boolean for required key {key!r}")
    return cast(bool, payload[key])


def normalize_handle_id(raw_id: str) -> str:
    """Normalize a Maestro query/export/upload/removal handle identifier.

    Maestro REST endpoints return handles prefixed with ``#`` (e.g. ``"#12345"``),
    which must be stripped before embedding the handle in follow-up URLs.
    """
    if not isinstance(raw_id, str):
        raise MaestroDataError(f"Handle ID must be a string, got {type(raw_id).__name__}")
    normalized = raw_id.strip().removeprefix("#").strip()
    if not normalized:
        raise MaestroDataError(f"Handle ID must not be empty: {raw_id!r}")
    return normalized


@dataclass(frozen=True, slots=True)
class _ScopedRef:
    """Shared implementation for scoped Maestro references (Scenario, Filter, Workbook)."""

    name: str
    scope: Scope = SCOPE_PUBLIC

    def __post_init__(self) -> None:
        _require_non_empty_str(self.name, field_name="name")
        _require_scope(self.scope, field_name="scope")

    def to_api_dict(self) -> dict[str, str]:
        """Serialize to Maestro REST JSON shape ``{"Name": ..., "Scope": ...}``."""
        return {"Name": self.name, "Scope": self.scope}

    @classmethod
    def from_api_dict(cls, data: Mapping[str, Any]) -> Self:
        """Deserialize from Maestro REST JSON shape ``{"Name": ..., "Scope": ...}``."""
        mapping = _require_mapping(data, context=cls.__name__)
        name = _require_non_empty_str(mapping.get("Name"), field_name="Name")
        scope = _require_scope(mapping.get("Scope"), field_name="Scope")
        return cls(name=name, scope=scope)


@dataclass(frozen=True, slots=True)
class ScenarioRef(_ScopedRef):
    """Reference to a Kinaxis Maestro scenario."""


@dataclass(frozen=True, slots=True)
class FilterRef(_ScopedRef):
    """Reference to a Kinaxis Maestro workbook/worksheet filter."""


@dataclass(frozen=True, slots=True)
class WorkbookRef(_ScopedRef):
    """Reference to a Kinaxis Maestro workbook."""


ENTERPRISE_DATA_SCENARIO = ScenarioRef(name="Enterprise Data", scope=SCOPE_PUBLIC)
ALL_PARTS_FILTER = FilterRef(name="All Parts", scope=SCOPE_PUBLIC)


@dataclass(frozen=True, slots=True)
class TableRef:
    """Reference to a namespace-qualified Maestro table (e.g. ``Mfg::Part``)."""

    namespace: str
    name: str

    def __post_init__(self) -> None:
        _require_non_empty_str(self.namespace, field_name="namespace")
        _require_non_empty_str(self.name, field_name="name")

    @property
    def qualified_name(self) -> str:
        """Return the canonical ``Namespace::Name`` identifier."""
        return f"{self.namespace}::{self.name}"

    def __str__(self) -> str:
        return self.qualified_name

    def to_api_dict(self) -> dict[str, str]:
        """Serialize to Maestro REST JSON shape ``{"Namespace": ..., "Name": ...}``."""
        return {"Namespace": self.namespace, "Name": self.name}

    @classmethod
    def parse(cls, qualified_name: str) -> TableRef:
        """Parse a ``Namespace::Name`` string into a :class:`TableRef`."""
        _require_non_empty_str(qualified_name, field_name="qualified_name")
        parts = qualified_name.split("::")
        if len(parts) != 2:
            raise MaestroDataError(
                f"Invalid table reference {qualified_name!r}; expected 'Namespace::Table'"
            )
        namespace, name = parts[0].strip(), parts[1].strip()
        if not namespace or not name:
            raise MaestroDataError(
                f"Invalid table reference {qualified_name!r}; expected 'Namespace::Table'"
            )
        return cls(namespace=namespace, name=name)

    @classmethod
    def from_api_dict(cls, data: Mapping[str, Any]) -> TableRef:
        """Deserialize from Maestro REST JSON shape ``{"Namespace": ..., "Name": ...}``."""
        mapping = _require_mapping(data, context=cls.__name__)
        namespace = _require_non_empty_str(mapping.get("Namespace"), field_name="Namespace")
        name = _require_non_empty_str(mapping.get("Name"), field_name="Name")
        return cls(namespace=namespace, name=name)


def _optional_count_map(data: Mapping[str, Any], field_name: str) -> dict[str, int]:
    raw = data.get(field_name)
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise MaestroDataError(f"{field_name} must be a mapping or null, got {type(raw).__name__}")
    parsed: dict[str, int] = {}
    for key, val in raw.items():
        if isinstance(val, bool) or not isinstance(val, int):
            raise MaestroDataError(f"{field_name}[{key!r}] must be an integer, got {val!r}")
        parsed[str(key)] = val
    return parsed


@dataclass(frozen=True, slots=True)
class BulkOperationResult:
    """Typed result returned by bulk upload, remove, or dataupdate ``/complete`` endpoints."""

    status: str
    inserted: int = 0
    modified: int = 0
    deleted: int = 0
    errors: int = 0
    unchanged: int = 0
    auto_created: dict[str, int] = field(default_factory=dict)
    cascade_deleted: dict[str, int] = field(default_factory=dict)

    @property
    def is_success(self) -> bool:
        """Return True when the Maestro operation reported clean ``Success``."""
        return self.status == "Success" and self.errors == 0

    @classmethod
    def from_api_dict(cls, data: Mapping[str, Any]) -> BulkOperationResult:
        """Parse either a full response (``{"Results": {...}}``) or inner results dict."""
        mapping = _require_mapping(data, context=cls.__name__)
        inner = (
            _require_mapping(mapping["Results"], context="Results")
            if "Results" in mapping
            else mapping
        )
        status = _require_non_empty_str(inner.get("Status"), field_name="Status")
        return cls(
            status=status,
            inserted=_optional_int(inner, "InsertedRowCount"),
            modified=_optional_int(inner, "ModifiedRowCount"),
            deleted=_optional_int(inner, "DeleteRowCount"),
            errors=_optional_int(inner, "ErrorRowCount"),
            unchanged=_optional_int(inner, "UnchangedRowCount"),
            auto_created=_optional_count_map(inner, "AutoCreated"),
            cascade_deleted=_optional_count_map(inner, "CascadeDeleted"),
        )


@dataclass(frozen=True, slots=True)
class WorksheetImportResult:
    """Typed result returned by ``POST /integration/V1/data/workbook/import``."""

    status: str
    success: bool
    imported: int = 0
    inserted: int = 0
    modified: int = 0
    deleted: int = 0
    error_count: int = 0
    unchanged: int = 0
    errors: tuple[dict[str, Any], ...] = ()
    worksheet_name: str | None = None

    @classmethod
    def from_api_dict(cls, data: Mapping[str, Any]) -> WorksheetImportResult:
        """Parse a workbook import response containing ``Success`` and ``Worksheets``."""
        mapping = _require_mapping(data, context=cls.__name__)
        success = _require_bool(mapping, "Success")
        worksheets = mapping.get("Worksheets")
        if not isinstance(worksheets, list) or not worksheets:
            raise MaestroDataError("Worksheet import response missing non-empty 'Worksheets' list")
        ws = _require_mapping(worksheets[0], context="Worksheets[0]")

        error_count = _optional_int(ws, "ErrorRowCount")
        raw_status = ws.get("Status")
        if raw_status is not None:
            status = _require_non_empty_str(raw_status, field_name="Status")
        else:
            status = "Success" if success and error_count == 0 else "Failure"

        raw_ws_name = ws.get("WorksheetName")
        worksheet_name = raw_ws_name if isinstance(raw_ws_name, str) and raw_ws_name else None

        deleted = (
            _optional_int(ws, "DeletedRowCount")
            if "DeletedRowCount" in ws
            else _optional_int(ws, "DeleteRowCount")
        )

        raw_errors = ws.get("Errors")
        parsed_errors: list[dict[str, Any]] = []
        if isinstance(raw_errors, list):
            for entry in raw_errors:
                if isinstance(entry, Mapping):
                    parsed_errors.append(dict(entry))
                else:
                    parsed_errors.append({"detail": entry})
        elif isinstance(raw_errors, Mapping):
            parsed_errors.append(dict(raw_errors))

        return cls(
            status=status,
            success=success,
            imported=_optional_int(ws, "ImportedRowCount"),
            inserted=_optional_int(ws, "InsertedRowCount"),
            modified=_optional_int(ws, "ModifiedRowCount"),
            deleted=deleted,
            error_count=error_count,
            unchanged=_optional_int(ws, "UnchangedRowCount"),
            errors=tuple(parsed_errors),
            worksheet_name=worksheet_name,
        )


@dataclass(frozen=True, slots=True)
class ScriptResult:
    """Typed result returned by ``POST /integration/V1/script/{scope}/{name}``."""

    console: str
    value: Any
    status: str = "Success"

    @classmethod
    def from_api_dict(cls, data: Mapping[str, Any]) -> ScriptResult:
        """Parse a successful script execution response."""
        mapping = _require_mapping(data, context=cls.__name__)
        raw_console = mapping.get("Console")
        if raw_console is None:
            console = ""
        elif isinstance(raw_console, str):
            console = raw_console
        else:
            raise MaestroDataError(f"Expected string or None for 'Console', got {raw_console!r}")
        return cls(console=console, value=mapping.get("Value"), status="Success")
