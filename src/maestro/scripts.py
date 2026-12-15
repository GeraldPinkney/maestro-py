"""Kinaxis Maestro script execution resource and helper."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, cast
from urllib.parse import quote

from maestro.client import MaestroClient
from maestro.exceptions import MaestroDataError, MaestroScriptError
from maestro.models import SCOPE_PUBLIC, VALID_SCOPES, Scope, ScriptResult

ScriptStatus = Literal["Not Run", "Success", "Error"]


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

        raw_error = response_dict.get("ScriptError")
        if raw_error is not None:
            if not isinstance(raw_error, Mapping):
                raise MaestroDataError(
                    f"Expected mapping for ScriptError payload, got {type(raw_error).__name__}"
                )
            script_err = MaestroScriptError(
                code=str(raw_error.get("Code") or "UnknownError"),
                message=str(raw_error.get("Message") or ""),
                script_name=str(raw_error.get("ScriptName") or self._name),
                script_scope=str(raw_error.get("ScriptScope") or self._scope),
                console=str(raw_error.get("Console") or response_dict.get("Console") or ""),
                line=_optional_int(raw_error.get("Line")),
                character=_optional_int(raw_error.get("Character")),
            )
            self._status = "Error"
            self._last_error = script_err
            error_result = ScriptResult(
                console=script_err.console,
                value=None,
                status="Error",
            )
            self._last_result = error_result
            if raise_on_error:
                raise script_err
            return error_result

        result = ScriptResult.from_api_dict(response_dict)
        self._status = "Success"
        self._last_result = result
        return result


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
