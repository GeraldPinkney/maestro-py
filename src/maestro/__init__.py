"""Modern Python client library for Kinaxis Maestro (formerly RapidResponse)."""

from __future__ import annotations

from maestro.async_client import AsyncMaestroClient
from maestro.auth import AsyncAuthStrategy, AuthStrategy, BasicAuth, OAuth2ClientCredentialsAuth
from maestro.client import MaestroClient, MaestroConfig
from maestro.data_model import ColumnSchema, DataModel, TableSchema
from maestro.exceptions import (
    MaestroAuthError,
    MaestroConfigError,
    MaestroDataError,
    MaestroError,
    MaestroHTTPError,
    MaestroModelError,
    MaestroScriptError,
    redact_url,
)
from maestro.models import (
    ALL_PARTS_FILTER,
    ALL_SITES,
    ENTERPRISE_DATA_SCENARIO,
    BulkOperationResult,
    FilterRef,
    ScenarioRef,
    ScriptResult,
    TableRef,
    WorkbookRef,
    WorksheetImportResult,
    normalize_handle_id,
)
from maestro.scripts import (
    AsyncScript,
    AsyncScriptSubmission,
    Script,
    run_script,
    run_script_async,
)
from maestro.tables import DataRow, DataTable, calc_optimal_page_size, get_bulk_table_order
from maestro.workbooks import Cell, Workbook, Worksheet, WorksheetColumn, WorksheetRow
from maestro.workflows import (
    Workflow,
    WorkflowExecution,
    WorkflowInput,
    WorkflowStatus,
    run_workflow,
)

__version__ = "0.1.0"

__all__ = [
    "ALL_PARTS_FILTER",
    "ALL_SITES",
    "ENTERPRISE_DATA_SCENARIO",
    "AsyncAuthStrategy",
    "AsyncMaestroClient",
    "AsyncScript",
    "AsyncScriptSubmission",
    "AuthStrategy",
    "BasicAuth",
    "BulkOperationResult",
    "Cell",
    "ColumnSchema",
    "DataModel",
    "DataRow",
    "DataTable",
    "FilterRef",
    "MaestroAuthError",
    "MaestroClient",
    "MaestroConfig",
    "MaestroConfigError",
    "MaestroDataError",
    "MaestroError",
    "MaestroHTTPError",
    "MaestroModelError",
    "MaestroScriptError",
    "OAuth2ClientCredentialsAuth",
    "ScenarioRef",
    "Script",
    "ScriptResult",
    "TableRef",
    "TableSchema",
    "Workbook",
    "WorkbookRef",
    "Workflow",
    "WorkflowExecution",
    "WorkflowInput",
    "WorkflowStatus",
    "Worksheet",
    "WorksheetColumn",
    "WorksheetImportResult",
    "WorksheetRow",
    "__version__",
    "calc_optimal_page_size",
    "get_bulk_table_order",
    "normalize_handle_id",
    "redact_url",
    "run_script",
    "run_script_async",
    "run_workflow",
]
