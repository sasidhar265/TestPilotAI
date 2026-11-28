import pytest

from app.agents import TestStorageAgent as StorageAgent
from app.agents.runner import CopilotAgentRunner, CopilotTimeoutError
from app.agents.test_case_validator import TestCaseValidatorAgent
from app.core.config import Settings
from app.orchestration.agent_runtime import AgentRuntime
from app.repositories.memory import OrganizationalMemory
from app.schemas.models import ExecutionMode, GenerateRequest
from app.schemas.models import TestCase as Case
from app.schemas.models import TestCategory as Category
from app.schemas.models import TestStep as Step
from app.schemas.models import TestSuite as Suite


class FallbackGenerator:
    calls = 0

    async def generate(self, request):
        self.calls += 1
        return Suite(
            feature_name="Stay signed in",
            test_cases=[
                Case(
                    id="TC-001",
                    title="Retain authenticated session",
                    objective="Verify that the opted-in session persists",
                    category=Category.CRITICAL,
                    priority="P0",
                    execution_mode=ExecutionMode.AUTOMATION,
                    feasibility_reason="Session persistence is deterministically observable",
                    steps=[
                        Step(
                            action="Restart the browser after opting to stay signed in",
                            expected_result="The authenticated account page is displayed",
                        )
                    ],
                )
            ],
        )


@pytest.mark.asyncio
async def test_incomplete_coordinator_recovers_through_governed_pipeline(tmp_path) -> None:
    generator = FallbackGenerator()
    validator = TestCaseValidatorAgent()
    storage = StorageAgent(OrganizationalMemory(tmp_path / "memory.db"))
    runtime = AgentRuntime(Settings(), generator, validator, storage)  # type: ignore[arg-type]
    request = GenerateRequest(
        description="As a user, I want an option to stay logged in between browser sessions."
    )

    outcome = await runtime._recover_incomplete_run(request, None, None, [])

    assert generator.calls == 1
    assert outcome.validation.passed
    assert [event.tool for event in outcome.trace] == [
        "coordinator_recovery",
        "design_test_suite",
        "validate_test_suite",
        "store_validated_suite",
        "finish_run",
    ]
    assert storage.find(request) is not None


@pytest.mark.asyncio
async def test_coordinator_timeout_recovers_instead_of_failing_request(
    tmp_path, monkeypatch
) -> None:
    async def time_out_coordinator(self, **kwargs):
        raise CopilotTimeoutError(kwargs["timeout_error"])

    monkeypatch.setattr(CopilotAgentRunner, "invoke", time_out_coordinator)
    generator = FallbackGenerator()
    validator = TestCaseValidatorAgent()
    storage = StorageAgent(OrganizationalMemory(tmp_path / "memory.db"))
    runtime = AgentRuntime(Settings(), generator, validator, storage)  # type: ignore[arg-type]
    request = GenerateRequest(
        description="As a user, I want an option to stay logged in between browser sessions."
    )

    outcome = await runtime.run(request)

    assert outcome.validation.passed
    assert outcome.trace[0].tool == "coordinator_recovery"
    assert outcome.trace[-1].tool == "finish_run"


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["codex", "openai", "gemini"])
async def test_explicit_provider_never_invokes_copilot_coordinator(
    tmp_path, monkeypatch, selection
):
    from unittest.mock import AsyncMock

    invoke = AsyncMock(side_effect=AssertionError("Copilot must not be called"))
    monkeypatch.setattr(CopilotAgentRunner, "invoke", invoke)
    generator = FallbackGenerator()
    validator = TestCaseValidatorAgent()
    storage = StorageAgent(OrganizationalMemory(tmp_path / "memory.db"))
    runtime = AgentRuntime(Settings(), generator, validator, storage)  # type: ignore[arg-type]
    request = GenerateRequest(
        description="As a user, I want an option to stay logged in between browser sessions.",
        llm_model=selection,
    )
    outcome = await runtime.run(request)
    assert generator.calls == 1
    assert outcome.validation.passed
    assert outcome.trace[0].tool == "coordinate_selected_provider"
    assert outcome.trace[-1].tool == "finish_run"
    assert storage.find(request) is not None
    invoke.assert_not_awaited()
