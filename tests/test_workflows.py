"""Unit tests for Kinaxis Maestro Workflow REST execution, polling, and cancellation."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from maestro.auth import BasicAuth
from maestro.client import MaestroClient, MaestroConfig
from maestro.exceptions import MaestroDataError


def _make_client(handler: Any) -> MaestroClient:
    cfg = MaestroConfig(
        base_url="https://maestro.example.com/rapidresponse",
        auth=BasicAuth("ws_user", "secret-pw"),
    )
    return MaestroClient(cfg, transport=httpx.MockTransport(handler))


def test_workflow_get_inputs_and_validation() -> None:
    """Issue #47: GET /integration/V1/workflow/{scope}/{name} parses WorkflowInput schema."""
    from maestro import Workflow, WorkflowInput

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "WorkflowName": "Late Supply Main Workflow",
                "WorkflowScope": "Public",
                "Inputs": [
                    {
                        "Name": "OriginatingScenario",
                        "DataType": "Scenario",
                        "Description": "Source scenario",
                        "DefaultValue": "?shared:Approved Actions",
                    }
                ],
            },
        )

    with _make_client(handler) as client:
        wf = Workflow(client, "Late Supply Main Workflow", scope="Public")
        inputs = wf.get_inputs()
        assert inputs == (
            WorkflowInput(
                name="OriginatingScenario",
                data_type="Scenario",
                description="Source scenario",
                default_value="?shared:Approved Actions",
            ),
        )
        with pytest.raises(MaestroDataError):
            Workflow(client, "  ")
        with pytest.raises(MaestroDataError):
            Workflow(client, "Valid", scope="Shared")  # type: ignore[arg-type]

    assert seen_urls == [
        "https://maestro.example.com/rapidresponse/integration/V1/workflow/Public/"
        "Late%20Supply%20Main%20Workflow"
    ]


def test_workflow_start_wait_succeeded_failed_canceled_timeout_and_cancel() -> None:
    """Issue #47: workflow start, polling states, failure/cancel/timeout errors, and DELETE."""
    from maestro import Workflow, WorkflowExecution, WorkflowStatus, run_workflow

    polls = 0
    seen: list[tuple[str, str, Any]] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        nonlocal polls
        body = json.loads(request.read().decode("utf-8")) if request.content else None
        seen.append((request.method, str(request.url), body))
        if request.method == "POST":
            return httpx.Response(200, json={"ExecutionId": "53d999a4-922f-4566-8936-b3b5c7fd01fe"})
        if request.method == "DELETE":
            return httpx.Response(204)
        polls += 1
        if polls == 1:
            return httpx.Response(200, json={"WorkflowName": "Process", "Status": "Not Started"})
        if polls == 2:
            return httpx.Response(200, json={"WorkflowName": "Process", "Status": "In Progress"})
        return httpx.Response(200, json={"WorkflowName": "Process", "Status": "Succeeded"})

    now = [0.0]
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    with _make_client(ok_handler) as client:
        wf = Workflow(client, "Process", scope="Public", inputs={"TargetScenario": "?shared:Base"})
        execution = wf.start()
        assert isinstance(execution, WorkflowExecution)
        assert execution.execution_id == "53d999a4-922f-4566-8936-b3b5c7fd01fe"

        final_status = execution.wait(
            poll_interval=1.0,
            timeout=10.0,
            clock=fake_clock,
            sleep=fake_sleep,
        )
        assert final_status == WorkflowStatus(
            execution_id="53d999a4-922f-4566-8936-b3b5c7fd01fe",
            workflow_name="Process",
            status="Succeeded",
            details=None,
        )
        assert final_status.is_success is True
        assert final_status.is_terminal is True
        assert sleeps == [1.0, 1.0]

        execution.cancel()
        assert seen[-1] == (
            "DELETE",
            "https://maestro.example.com/rapidresponse/integration/V1/workflow/"
            "53d999a4-922f-4566-8936-b3b5c7fd01fe",
            None,
        )

    # Raw JSON string execution ID + run_workflow convenience helper
    def raw_id_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json="exec-raw-guid")
        return httpx.Response(200, json={"WorkflowName": "Quick", "Status": "Succeeded"})

    with _make_client(raw_id_handler) as client:
        st = run_workflow(client, "Quick", clock=fake_clock, sleep=fake_sleep)
        assert st.is_success is True
        assert st.execution_id == "exec-raw-guid"

    # Failed state (raise_on_error=True vs False)
    def failed_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"WorkflowExecutionId": "exec-fail"})
        return httpx.Response(
            200,
            json={"WorkflowName": "Broken", "Status": "Failed", "Details": "Step 2 failed"},
        )

    with _make_client(failed_handler) as client:
        wf_fail = Workflow(client, "Broken")
        with pytest.raises(MaestroDataError, match="Step 2 failed"):
            wf_fail.run(clock=fake_clock, sleep=fake_sleep)
        non_raising = wf_fail.run(raise_on_error=False, clock=fake_clock, sleep=fake_sleep)
        assert non_raising.is_failed is True
        assert non_raising.details == "Step 2 failed"

    # Canceled state
    def canceled_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"ExecutionId": "exec-cancel"})
        return httpx.Response(200, json={"WorkflowName": "StopMe", "Status": "Canceled"})

    with _make_client(canceled_handler) as client:
        wf_c = Workflow(client, "StopMe")
        with pytest.raises(MaestroDataError, match="Canceled"):
            wf_c.run(clock=fake_clock, sleep=fake_sleep)
        c_status = wf_c.run(raise_on_error=False, clock=fake_clock, sleep=fake_sleep)
        assert c_status.is_canceled is True

    # Timeout state
    now[0] = 0.0

    def slow_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"ExecutionId": "exec-slow"})
        return httpx.Response(200, json={"WorkflowName": "Slow", "Status": "In Progress"})

    with (
        _make_client(slow_handler) as client,
        pytest.raises(MaestroDataError, match="Timed out"),
    ):
        Workflow(client, "Slow").run(
            poll_interval=2.0,
            timeout=5.0,
            clock=fake_clock,
            sleep=fake_sleep,
        )
