"""Kinaxis Maestro Workflow REST execution, status polling, and cancellation."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import quote

from maestro.client import MaestroClient
from maestro.exceptions import MaestroDataError
from maestro.models import SCOPE_PUBLIC, VALID_SCOPES, Scope, normalize_handle_id

_WORKFLOW_SUCCESS_STATES = frozenset({"succeeded", "completed"})
_WORKFLOW_FAILED_STATES = frozenset({"failed", "error"})
_WORKFLOW_CANCELED_STATES = frozenset({"canceled", "cancelled"})
_WORKFLOW_TERMINAL_STATES = (
    _WORKFLOW_SUCCESS_STATES | _WORKFLOW_FAILED_STATES | _WORKFLOW_CANCELED_STATES
)


def _validate_workflow_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise MaestroDataError("Workflow name must be a non-empty string")
    return name


def _validate_workflow_scope(scope: str) -> Scope:
    if not isinstance(scope, str) or scope not in VALID_SCOPES:
        valid = ", ".join(sorted(VALID_SCOPES))
        raise MaestroDataError(f"Workflow scope must be one of {{{valid}}}, got {scope!r}")
    return cast(Scope, scope)


def _extract_execution_id(payload: Any) -> str:
    if isinstance(payload, str) and payload.strip():
        return normalize_handle_id(payload)
    if isinstance(payload, Mapping):
        for key in (
            "WorkflowExecutionId",
            "WorkflowExecutionID",
            "ExecutionId",
            "ExecutionID",
            "executionId",
            "executionID",
            "Id",
            "id",
        ):
            candidate = payload.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return normalize_handle_id(candidate)
    raise MaestroDataError(f"Workflow start response missing execution identifier: {payload!r}")


@dataclass(frozen=True, slots=True)
class WorkflowInput:
    """Metadata describing an input parameter for a Kinaxis Maestro workflow."""

    name: str
    data_type: str
    description: str = ""
    default_value: str | None = None

    @classmethod
    def from_api_dict(cls, data: Mapping[str, Any]) -> WorkflowInput:
        if not isinstance(data, Mapping):
            raise MaestroDataError(f"Expected mapping for WorkflowInput, got {type(data).__name__}")
        raw_name = data.get("Name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise MaestroDataError("WorkflowInput missing non-empty 'Name'")
        raw_type = data.get("DataType")
        data_type = str(raw_type) if raw_type is not None else ""
        raw_desc = data.get("Description")
        description = str(raw_desc) if raw_desc is not None else ""
        raw_default = data.get("DefaultValue")
        default_value = str(raw_default) if raw_default is not None else None
        return cls(
            name=raw_name,
            data_type=data_type,
            description=description,
            default_value=default_value,
        )


@dataclass(frozen=True, slots=True)
class WorkflowStatus:
    """Status snapshot returned by ``GET /integration/V1/workflow/{execution_id}``."""

    execution_id: str
    workflow_name: str
    status: str
    details: str | None = None

    @property
    def _normalized_status(self) -> str:
        return self.status.strip().lower()

    @property
    def is_success(self) -> bool:
        return self._normalized_status in _WORKFLOW_SUCCESS_STATES

    @property
    def is_failed(self) -> bool:
        return self._normalized_status in _WORKFLOW_FAILED_STATES

    @property
    def is_canceled(self) -> bool:
        return self._normalized_status in _WORKFLOW_CANCELED_STATES

    @property
    def is_terminal(self) -> bool:
        return self._normalized_status in _WORKFLOW_TERMINAL_STATES

    @classmethod
    def from_api_dict(
        cls,
        data: Mapping[str, Any],
        *,
        execution_id: str,
        default_workflow_name: str = "",
    ) -> WorkflowStatus:
        if not isinstance(data, Mapping):
            raise MaestroDataError(
                f"Expected mapping for WorkflowStatus, got {type(data).__name__}"
            )
        raw_status = data.get("Status")
        if not isinstance(raw_status, str) or not raw_status.strip():
            raise MaestroDataError("Workflow status response missing non-empty 'Status'")
        raw_name = data.get("WorkflowName")
        workflow_name = (
            raw_name if isinstance(raw_name, str) and raw_name.strip() else default_workflow_name
        )
        raw_details = data.get("Details")
        details = str(raw_details) if raw_details is not None and str(raw_details) != "" else None
        return cls(
            execution_id=normalize_handle_id(execution_id),
            workflow_name=workflow_name,
            status=raw_status.strip(),
            details=details,
        )


class WorkflowExecution:
    """Handle for a running or completed Kinaxis Maestro workflow execution."""

    def __init__(
        self,
        client: MaestroClient,
        *,
        execution_id: str,
        workflow_name: str,
        workflow_scope: Scope = SCOPE_PUBLIC,
    ) -> None:
        self._client = client
        self._execution_id = normalize_handle_id(execution_id)
        self._workflow_name = workflow_name
        self._workflow_scope: Scope = workflow_scope

    @property
    def execution_id(self) -> str:
        return self._execution_id

    @property
    def workflow_name(self) -> str:
        return self._workflow_name

    @property
    def workflow_scope(self) -> Scope:
        return self._workflow_scope

    def __repr__(self) -> str:
        return (
            f"WorkflowExecution(execution_id={self._execution_id!r}, "
            f"workflow_name={self._workflow_name!r})"
        )

    def refresh(self) -> WorkflowStatus:
        """Fetch current status from ``GET /integration/V1/workflow/{execution_id}``."""
        payload = self._client.get_json(f"{self._client.workflow_url}/{self._execution_id}")
        return WorkflowStatus.from_api_dict(
            payload,
            execution_id=self._execution_id,
            default_workflow_name=self._workflow_name,
        )

    def cancel(self) -> None:
        """Cancel this workflow execution via ``DELETE /integration/V1/workflow/{id}``."""
        self._client.request("DELETE", f"{self._client.workflow_url}/{self._execution_id}")

    def wait(
        self,
        *,
        poll_interval: float = 2.0,
        timeout: float = 300.0,
        raise_on_error: bool = True,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> WorkflowStatus:
        """Poll workflow status until terminal state or timeout."""
        if poll_interval < 0:
            raise MaestroDataError(f"poll_interval must be >= 0, got {poll_interval}")
        if timeout < 0:
            raise MaestroDataError(f"timeout must be >= 0, got {timeout}")

        deadline = clock() + timeout
        while True:
            status = self.refresh()
            if status.is_success:
                return status
            if status.is_failed:
                if raise_on_error:
                    detail_suffix = f": {status.details}" if status.details else ""
                    raise MaestroDataError(
                        f"Workflow {self._workflow_scope}::{status.workflow_name} "
                        f"({self._execution_id}) failed{detail_suffix}",
                        details={
                            "execution_id": self._execution_id,
                            "status": status.status,
                            "details": status.details,
                        },
                    )
                return status
            if status.is_canceled:
                if raise_on_error:
                    raise MaestroDataError(
                        f"Workflow {self._workflow_scope}::{status.workflow_name} "
                        f"({self._execution_id}) status is {status.status}",
                        details={
                            "execution_id": self._execution_id,
                            "status": status.status,
                        },
                    )
                return status

            remaining = deadline - clock()
            if remaining <= 0:
                raise MaestroDataError(
                    f"Timed out waiting for workflow {self._workflow_scope}::{self._workflow_name} "
                    f"({self._execution_id}) after {timeout}s",
                    details={
                        "execution_id": self._execution_id,
                        "last_status": status.status,
                    },
                )
            sleep(min(poll_interval, remaining))


class Workflow:
    """Represents a Kinaxis Maestro workflow executable via ``/integration/V1/workflow``."""

    def __init__(
        self,
        client: MaestroClient,
        name: str,
        *,
        scope: Scope = SCOPE_PUBLIC,
        inputs: Mapping[str, Any] | None = None,
    ) -> None:
        self._client = client
        self._name = _validate_workflow_name(name)
        self._scope: Scope = _validate_workflow_scope(scope)
        self._inputs: dict[str, Any] = dict(inputs) if inputs is not None else {}

    @property
    def client(self) -> MaestroClient:
        return self._client

    @property
    def name(self) -> str:
        return self._name

    @property
    def scope(self) -> Scope:
        return self._scope

    @property
    def inputs(self) -> dict[str, Any]:
        return self._inputs

    @inputs.setter
    def inputs(self, new_inputs: Mapping[str, Any]) -> None:
        self._inputs = dict(new_inputs)

    def _endpoint_url(self) -> str:
        encoded_name = quote(self._name, safe="")
        return f"{self._client.workflow_url}/{self._scope}/{encoded_name}"

    def get_inputs(self) -> tuple[WorkflowInput, ...]:
        """Retrieve workflow input requirements via ``GET /workflow/{scope}/{name}``."""
        payload = self._client.get_json(self._endpoint_url())
        raw_inputs = payload.get("Inputs")
        if raw_inputs is None:
            return ()
        if not isinstance(raw_inputs, list):
            raise MaestroDataError(
                f"Expected list for workflow 'Inputs', got {type(raw_inputs).__name__}"
            )
        return tuple(WorkflowInput.from_api_dict(entry) for entry in raw_inputs)

    def start(self, *, inputs: Mapping[str, Any] | None = None) -> WorkflowExecution:
        """Start the workflow via ``POST /integration/V1/workflow/{scope}/{name}``."""
        payload = dict(inputs) if inputs is not None else dict(self._inputs)
        response = self._client.request("POST", self._endpoint_url(), json_body=payload)
        try:
            parsed: Any = response.json()
        except ValueError as exc:
            raise MaestroDataError(
                f"Workflow start returned non-JSON body: {response.text[:200]!r}"
            ) from exc
        execution_id = _extract_execution_id(parsed)
        return WorkflowExecution(
            self._client,
            execution_id=execution_id,
            workflow_name=self._name,
            workflow_scope=self._scope,
        )

    def get_status(self, execution_id: str) -> WorkflowStatus:
        """Fetch status for an existing workflow ``execution_id``."""
        return WorkflowExecution(
            self._client,
            execution_id=execution_id,
            workflow_name=self._name,
            workflow_scope=self._scope,
        ).refresh()

    def cancel(self, execution_id: str) -> None:
        """Cancel an existing workflow ``execution_id``."""
        WorkflowExecution(
            self._client,
            execution_id=execution_id,
            workflow_name=self._name,
            workflow_scope=self._scope,
        ).cancel()

    def run(
        self,
        *,
        inputs: Mapping[str, Any] | None = None,
        poll_interval: float = 2.0,
        timeout: float = 300.0,
        raise_on_error: bool = True,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> WorkflowStatus:
        """Start the workflow and poll until completion, failure, cancellation, or timeout."""
        execution = self.start(inputs=inputs)
        return execution.wait(
            poll_interval=poll_interval,
            timeout=timeout,
            raise_on_error=raise_on_error,
            clock=clock,
            sleep=sleep,
        )


def run_workflow(
    client: MaestroClient,
    name: str,
    *,
    scope: Scope = SCOPE_PUBLIC,
    inputs: Mapping[str, Any] | None = None,
    poll_interval: float = 2.0,
    timeout: float = 300.0,
    raise_on_error: bool = True,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> WorkflowStatus:
    """Convenience one-shot helper to start a Kinaxis Maestro workflow and wait for completion."""
    return Workflow(client, name, scope=scope, inputs=inputs).run(
        poll_interval=poll_interval,
        timeout=timeout,
        raise_on_error=raise_on_error,
        clock=clock,
        sleep=sleep,
    )
