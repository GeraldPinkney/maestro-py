"""Kinaxis Maestro script execution resources (sync and async) and helpers."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast
from urllib.parse import quote

from maestro.client import MaestroClient
from maestro.exceptions import MaestroDataError, MaestroScriptError, redact_url
from maestro.models import (
    SCOPE_PUBLIC,
    VALID_SCOPES,
    Scope,
    ScriptResult,
    normalize_handle_id,
)

ScriptStatus = Literal["Not Run", "Accepted", "Success", "Error"]

_ASYNC_TERMINAL_SUCCESS = frozenset({"completed", "succeeded", "success"})
_ASYNC_TERMINAL_FAILURE = frozenset({"failed", "error"})
_ASYNC_TERMINAL_CANCELED = frozenset({"canceled", "cancelled"})


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _validate_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise MaestroDataError("Script name must be a non-empty string")
    return name


def _validate_scope(scope: str) -> Scope:
    if not isinstance(scope, str) or scope not in VALID_SCOPES:
        valid = ", ".join(sorted(VALID_SCOPES))
        raise MaestroDataError(f"Script scope must be one of {{{valid}}}, got {scope!r}")
    return cast(Scope, scope)


def _parse_script_response(
    response_dict: Mapping[str, Any],
    *,
    script_name: str,
    script_scope: Scope,
) -> tuple[ScriptResult, MaestroScriptError | None]:
    raw_error = response_dict.get("ScriptError")
    if raw_error is not None:
        if not isinstance(raw_error, Mapping):
            raise MaestroDataError(
                f"Expected mapping for ScriptError payload, got {type(raw_error).__name__}"
            )
        script_err = MaestroScriptError(
            code=str(raw_error.get("Code") or "UnknownError"),
            message=str(raw_error.get("Message") or ""),
            script_name=str(raw_error.get("ScriptName") or script_name),
            script_scope=str(raw_error.get("ScriptScope") or script_scope),
            console=str(raw_error.get("Console") or response_dict.get("Console") or ""),
            line=_optional_int(raw_error.get("Line")),
            character=_optional_int(raw_error.get("Character")),
        )
        error_result = ScriptResult(
            console=script_err.console,
            value=None,
            status="Error",
        )
        return error_result, script_err

    return ScriptResult.from_api_dict(response_dict), None


@dataclass(frozen=True, slots=True)
class AsyncScriptSubmission:
    """Result returned when submitting a script to ``/integration/V1/async/script``."""

    script_name: str
    script_scope: Scope
    status_code: int
    accepted: bool
    execution_id: str | None = None
    location: str | None = None
    raw_body: str = ""


def _submit_async_script(
    client: MaestroClient,
    *,
    name: str,
    scope: Scope,
    parameters: Mapping[str, Any],
) -> AsyncScriptSubmission:
    encoded_name = quote(name, safe="")
    url = f"{client.async_script_url}/{scope}/{encoded_name}"
    response = client.request("POST", url, json_body=dict(parameters))
    raw_body = response.text
    raw_location = response.headers.get("Location")
    safe_location = redact_url(raw_location) if raw_location else None

    execution_id: str | None = None
    if raw_body.strip():
        try:
            parsed = response.json()
        except ValueError:
            parsed = None
        if isinstance(parsed, Mapping):
            for key in ("ExecutionId", "executionId", "ExecutionID", "Id", "id"):
                candidate = parsed.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    execution_id = normalize_handle_id(candidate)
                    break

    return AsyncScriptSubmission(
        script_name=name,
        script_scope=scope,
        status_code=response.status_code,
        accepted=response.status_code in {200, 202},
        execution_id=execution_id,
        location=safe_location,
        raw_body=raw_body,
    )


class Script:
    """Represents a Kinaxis Maestro server-side script executable via REST."""

    def __init__(
        self,
        client: MaestroClient,
        name: str,
        *,
        scope: Scope = SCOPE_PUBLIC,
        parameters: Mapping[str, Any] | None = None,
    ) -> None:
        self._client = client
        self._name = _validate_name(name)
        self._scope: Scope = _validate_scope(scope)
        self._parameters: dict[str, Any] = dict(parameters) if parameters is not None else {}

        self._status: ScriptStatus = "Not Run"
        self._last_result: ScriptResult | None = None
        self._last_error: MaestroScriptError | None = None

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
    def qualified_name(self) -> dict[str, str]:
        return {"Name": self._name, "Scope": self._scope}

    @property
    def parameters(self) -> dict[str, Any]:
        return self._parameters

    @parameters.setter
    def parameters(self, new_parameters: Mapping[str, Any]) -> None:
        self._parameters = dict(new_parameters)

    @property
    def status(self) -> ScriptStatus:
        return self._status

    @property
    def last_result(self) -> ScriptResult | None:
        return self._last_result

    @property
    def last_error(self) -> MaestroScriptError | None:
        return self._last_error

    @property
    def console(self) -> str:
        if self._last_result is not None:
            return self._last_result.console
        if self._last_error is not None:
            return self._last_error.console
        return ""

    @property
    def value(self) -> Any:
        if self._last_result is not None:
            return self._last_result.value
        return None

    def __repr__(self) -> str:
        return (
            f"Script(name={self._name!r}, scope={self._scope!r}, "
            f"status={self._status!r}, parameters={self._parameters!r})"
        )

    def _build_url(self) -> str:
        encoded_name = quote(self._name, safe="")
        return f"{self._client.script_url}/{self._scope}/{encoded_name}"

    def execute(
        self,
        *,
        parameters: Mapping[str, Any] | None = None,
        raise_on_error: bool = True,
    ) -> ScriptResult:
        """Execute the script via ``POST /integration/V1/script/{scope}/{name}``.

        Resets prior run state before issuing the request. When Maestro returns
        a ``ScriptError`` object, raises :class:`MaestroScriptError` by default
        (or returns a ``ScriptResult(status="Error", ...)`` when
        ``raise_on_error=False``).
        """
        self._status = "Not Run"
        self._last_result = None
        self._last_error = None

        payload = dict(parameters) if parameters is not None else dict(self._parameters)
        response_dict = self._client.post_json(self._build_url(), json_body=payload)
        result, script_err = _parse_script_response(
            response_dict,
            script_name=self._name,
            script_scope=self._scope,
        )
        if script_err is not None:
            self._status = "Error"
            self._last_error = script_err
            self._last_result = result
            if raise_on_error:
                raise script_err
            return result

        self._status = "Success"
        self._last_result = result
        return result

    def execute_async(
        self,
        *,
        parameters: Mapping[str, Any] | None = None,
    ) -> AsyncScriptSubmission:
        """Submit this script via ``POST /integration/V1/async/script/{scope}/{name}``.

        Per Chapter 17 of the Maestro Web Services Guide, standard Maestro returns
        HTTP ``202 Accepted`` with an empty body and runs the script in the background.
        """
        self._status = "Not Run"
        self._last_result = None
        self._last_error = None

        payload = dict(parameters) if parameters is not None else dict(self._parameters)
        submission = _submit_async_script(
            self._client,
            name=self._name,
            scope=self._scope,
            parameters=payload,
        )
        if submission.accepted:
            self._status = "Accepted"
        return submission


class AsyncScript:
    """Asynchronous Kinaxis Maestro script runner for ``/integration/V1/async/script``.

    Standard Maestro deployments return fire-and-forget ``202 Accepted`` with an
    empty body on :meth:`submit`. When a deployment returns an execution handle,
    :meth:`get_status`, :meth:`wait`, and :meth:`cancel` support polling and
    cancellation against ``/integration/V1/async/script/{execution_id}``.
    """

    def __init__(
        self,
        client: MaestroClient,
        name: str,
        *,
        scope: Scope = SCOPE_PUBLIC,
        parameters: Mapping[str, Any] | None = None,
    ) -> None:
        self._client = client
        self._name = _validate_name(name)
        self._scope: Scope = _validate_scope(scope)
        self._parameters: dict[str, Any] = dict(parameters) if parameters is not None else {}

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
    def parameters(self) -> dict[str, Any]:
        return self._parameters

    @parameters.setter
    def parameters(self, new_parameters: Mapping[str, Any]) -> None:
        self._parameters = dict(new_parameters)

    def submit(
        self,
        *,
        parameters: Mapping[str, Any] | None = None,
    ) -> AsyncScriptSubmission:
        """Submit this script to ``POST /integration/V1/async/script/{scope}/{name}``."""
        payload = dict(parameters) if parameters is not None else dict(self._parameters)
        return _submit_async_script(
            self._client,
            name=self._name,
            scope=self._scope,
            parameters=payload,
        )

    def get_status(self, execution_id: str) -> dict[str, Any]:
        """Fetch execution status from ``GET /integration/V1/async/script/{execution_id}``."""
        normalized = normalize_handle_id(execution_id)
        return self._client.get_json(f"{self._client.async_script_url}/{normalized}")

    def cancel(self, execution_id: str) -> None:
        """Cancel a running async script via ``DELETE /integration/V1/async/script/{id}``."""
        normalized = normalize_handle_id(execution_id)
        self._client.request("DELETE", f"{self._client.async_script_url}/{normalized}")

    def wait(
        self,
        execution_id: str,
        *,
        poll_interval: float = 2.0,
        timeout: float = 300.0,
        raise_on_error: bool = True,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> ScriptResult:
        """Poll ``get_status()`` until completion, error, cancellation, or timeout."""
        if poll_interval < 0:
            raise MaestroDataError(f"poll_interval must be >= 0, got {poll_interval}")
        if timeout < 0:
            raise MaestroDataError(f"timeout must be >= 0, got {timeout}")

        deadline = clock() + timeout
        while True:
            payload = self.get_status(execution_id)
            raw_status = str(payload.get("Status") or payload.get("status") or "").strip().lower()

            if payload.get("ScriptError") is not None or raw_status in _ASYNC_TERMINAL_FAILURE:
                result, script_err = _parse_script_response(
                    payload,
                    script_name=self._name,
                    script_scope=self._scope,
                )
                if script_err is None:
                    detail = str(payload.get("Details") or payload.get("Message") or raw_status)
                    script_err = MaestroScriptError(
                        code="AsyncScriptError",
                        message=detail,
                        script_name=self._name,
                        script_scope=self._scope,
                        console=str(payload.get("Console") or ""),
                    )
                    result = ScriptResult(console=script_err.console, value=None, status="Error")
                if raise_on_error:
                    raise script_err
                return result

            if raw_status in _ASYNC_TERMINAL_CANCELED:
                raise MaestroDataError(
                    f"Async script {self._scope}::{self._name} ({execution_id}) was canceled",
                    details={"execution_id": execution_id, "status": raw_status},
                )

            if raw_status in _ASYNC_TERMINAL_SUCCESS:
                return ScriptResult.from_api_dict(payload)

            remaining = deadline - clock()
            if remaining <= 0:
                raise MaestroDataError(
                    f"Timed out waiting for async script {self._scope}::{self._name} "
                    f"({execution_id}) after {timeout}s",
                    details={"execution_id": execution_id, "last_status": raw_status},
                )
            sleep(min(poll_interval, remaining))


def run_script(
    client: MaestroClient,
    name: str,
    *,
    scope: Scope = SCOPE_PUBLIC,
    parameters: Mapping[str, Any] | None = None,
    raise_on_error: bool = True,
) -> ScriptResult:
    """Convenience one-shot helper to execute a Kinaxis Maestro script."""
    return Script(client, name, scope=scope, parameters=parameters).execute(
        raise_on_error=raise_on_error
    )


def run_script_async(
    client: MaestroClient,
    name: str,
    *,
    scope: Scope = SCOPE_PUBLIC,
    parameters: Mapping[str, Any] | None = None,
) -> AsyncScriptSubmission:
    """Convenience one-shot helper to submit an asynchronous Kinaxis Maestro script."""
    return AsyncScript(client, name, scope=scope, parameters=parameters).submit()
