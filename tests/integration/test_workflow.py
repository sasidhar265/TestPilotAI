"""Stage handoff integrity and provider composition, without live model dependencies."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.agents.workflow_agent import WorkflowAgent
from app.agents.workflow_agent import test_case_batches as build_batches
from app.agents.workflow_agent import test_case_request as build_request
from app.api.workflow_routes import (
    ExecutionPlanRequest,
    create_cases,
    execution_plan,
    link_story_coverage,
    missing_scenario_ids,
    repair_scenario_coverage,
)
from app.core.config import Settings
from app.schemas.models import GenerateRequest, GenerationTarget
from app.schemas.workflow_models import ScenarioHandoff, Scenarios, Stories, StoryHandoff

FIXTURES = json.loads(Path("automation/frameworks/repository/Input/Workflow.Json").read_text())


def handoff():
    return ScenarioHandoff.model_validate(FIXTURES["approved-scenarios"]["body"])


def test_story_evidence_must_be_in_original_source():
    with pytest.raises(ValidationError, match="exact, contiguous quote") as error:
        StoryHandoff.model_validate(FIXTURES["ungrounded-stories"]["body"])
    assert "source_excerpt" in str(error.value)
    assert "request.description" in str(error.value)


def test_scenario_rejects_unknown_story_and_duplicate_ids():
    with pytest.raises(ValidationError, match="unknown story"):
        ScenarioHandoff.model_validate(FIXTURES["orphan-scenarios"]["body"])
    data = copy.deepcopy(FIXTURES["approved-scenarios"]["body"])
    data["scenarios"]["scenarios"] *= 2
    with pytest.raises(ValidationError, match="unique"):
        ScenarioHandoff.model_validate(data)


def test_scenario_cannot_invent_acceptance_criteria():
    data = copy.deepcopy(FIXTURES["approved-scenarios"]["body"])
    data["scenarios"]["scenarios"][0]["acceptance_criteria"] = ["An invented business rule"]
    with pytest.raises(ValidationError, match="acceptance criteria"):
        ScenarioHandoff.model_validate(data)


def test_conversion_preserves_source_target_and_traceability_instructions():
    source = handoff()
    source.request.generation_target = GenerationTarget.MANUAL
    result = build_request(source)
    assert result.description == source.request.description
    assert result.generation_target == "manual"
    assert '"ST-001"' in result.additional_context
    assert '"SC-001"' in result.additional_context
    assert "acceptance_criteria_covered" in result.additional_context


def test_large_reviewed_handoff_keeps_all_scenarios_and_source_context():
    data = copy.deepcopy(FIXTURES["approved-scenarios"]["body"])
    story = data["stories"]["stories"][0]
    scenario = data["scenarios"]["scenarios"][0]
    data["request"]["additional_context"] = "Reviewed test plan: preserve the exit criteria."
    data["stories"]["stories"] = [{**story, "id": f"ST-{i:03d}"} for i in range(1, 23)]
    data["scenarios"]["scenarios"] = [
        {
            **scenario,
            "id": f"SC-{i:03d}",
            "story_id": f"ST-{(i - 1) % 22 + 1:03d}",
            "action": "Verify the source behavior. " * 48,
            "expected_result": "The result matches the approved criteria. " * 42,
        }
        for i in range(1, 62)
    ]
    source = ScenarioHandoff.model_validate(data)
    batches = build_batches(source)
    assert len(batches) > 1
    assert [scenario for batch in batches for scenario in batch.scenarios.scenarios] == (
        source.scenarios.scenarios
    )
    assert {story.id for batch in batches for story in batch.stories.stories} == {
        story.id for story in source.stories.stories
    }
    for batch in batches:
        request = build_request(batch)
        assert request.description == source.request.description
        assert request.additional_context.startswith(source.request.additional_context)
        assert len(request.additional_context) <= 100_000


@pytest.mark.asyncio
async def test_agents_load_markdown_and_validate_provider_output(tmp_path):
    source = handoff()
    agent = WorkflowAgent(
        Settings(_env_file=None, organizational_memory_path=tmp_path / "memory.db")
    )
    agent.requirements_validator = SimpleNamespace(require=AsyncMock())
    agent.runner.generate_structured = AsyncMock(return_value=source.stories)
    assert await agent.stories(source.request) == source.stories
    call = agent.runner.generate_structured.call_args
    assert "senior business analyst" in call.kwargs["instructions"]
    assert "reference_only" in call.kwargs["instructions"]
    assert "BUSINESS ANALYSIS KNOWLEDGE" in call.kwargs["prompt"]
    assert "DOMAIN-PROFILE" in call.kwargs["prompt"]
    assert "stage 2" in call.kwargs["instructions"]
    assert "exact, contiguous quote" in call.kwargs["instructions"]
    assert call.kwargs["validate"](source.stories) == source.stories
    assert call.args[0].output_model is Stories
    agent.runner.generate_structured = AsyncMock(return_value=source.scenarios)
    assert await agent.scenarios(source) == source.scenarios
    call = agent.runner.generate_structured.call_args
    assert "stage 3" in call.kwargs["instructions"]
    assert call.args[0].output_model is Scenarios


@pytest.mark.asyncio
async def test_coverage_repair_preserves_cases_and_requests_only_missing_scenarios():
    from tests.integration.test_automation_execution_agent import automation_suite

    data = copy.deepcopy(FIXTURES["approved-scenarios"]["body"])
    scenarios = data["scenarios"]["scenarios"]
    scenarios.append({**scenarios[0], "id": "SC-002"})
    source = ScenarioHandoff.model_validate(data)
    first = automation_suite()
    first.test_cases[0].acceptance_criteria_covered = ["sc-001"]
    second = automation_suite()
    second.test_cases[0].acceptance_criteria_covered = ["SC-002"]
    pipeline = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(suite=second)))

    linked = link_story_coverage(source, first)
    assert linked.test_cases[0].acceptance_criteria_covered[-2:] == ["SC-001", "ST-001"]
    missing = missing_scenario_ids(source, linked)
    assert missing == {"SC-002"}
    recovered = await repair_scenario_coverage(source, linked, missing, pipeline)
    assert recovered[0] == linked
    assert recovered[1].test_cases[0].acceptance_criteria_covered == ["SC-002", "ST-001"]
    request = pipeline.run.call_args.args[0]
    assert request.llm_model == source.request.llm_model
    assert '"SC-001"' not in request.additional_context
    assert '"SC-002"' in request.additional_context


@pytest.mark.asyncio
async def test_test_case_stage_rejects_missing_handoff_coverage():
    from fastapi import HTTPException

    from tests.integration.test_automation_execution_agent import automation_suite

    pipeline = SimpleNamespace(
        run=AsyncMock(return_value=SimpleNamespace(suite=automation_suite()))
    )
    with pytest.raises(HTTPException, match="story/scenario"):
        await create_cases(handoff(), pipeline)


def test_execution_plan_does_not_confuse_repository_checks_with_generated_suite():
    from tests.integration.test_automation_execution_agent import automation_suite

    suite = automation_suite()
    plan = execution_plan(
        ExecutionPlanRequest(
            suite=suite, request=GenerateRequest(description="Check service health")
        ),
        Settings(_env_file=None),
    )
    assert not plan["ready"]
    assert "match this suite exactly" in plan["reason"]
    assert all(case["feature_file"] == "Features/generated.feature" for case in plan["cases"])


def test_scenarios_cannot_drop_a_story_acceptance_criterion():
    data = copy.deepcopy(FIXTURES["approved-scenarios"]["body"])
    data["stories"]["stories"][0]["acceptance_criteria"].append(
        "Preserve the complete source text."
    )
    with pytest.raises(ValidationError, match="every acceptance criterion"):
        ScenarioHandoff.model_validate(data)


def test_actual_runner_case_names_redact_target_credentials(tmp_path):
    from app.agents.automation_execution_agent import _test_results

    path = tmp_path / "results.trx"
    path.write_text(
        '<TestRun><Results><UnitTestResult testName="case(secret-token)" '
        'outcome="Failed" duration="00:00:01"><Output><ErrorInfo>'
        "<Message>secret-token failed the assertion</Message></ErrorInfo></Output>"
        "</UnitTestResult></Results></TestRun>"
    )
    result = _test_results(path, ["secret-token"])
    assert result == [
        {
            "name": "case([redacted])",
            "status": "Failed",
            "duration": "00:00:01",
            "error": "[redacted] failed the assertion",
        }
    ]


@pytest.mark.asyncio
async def test_workflow_evidence_describes_current_functionality_and_agent_checks(
    tmp_path, monkeypatch
):
    events = []
    monkeypatch.setattr(
        "app.agents.workflow_agent.publish_lifecycle_event", lambda *event: events.append(event)
    )
    source = handoff()
    settings = Settings(_env_file=None, organizational_memory_enabled=False)
    agent = WorkflowAgent(settings)
    agent.requirements_validator = SimpleNamespace(require=AsyncMock())
    agent.runner.generate_structured = AsyncMock(return_value=source.stories)
    first = source.request.model_copy(
        update={"description": "Document import\n" + source.request.description}
    )
    await agent.stories(first)
    first_basis = next(e[3] for e in events if e[0] == "Story Agent" and e[1] == "validation_basis")
    assert "Document import" in first_basis
    assert "exact source excerpts" in first_basis
    first_reference = next(e[3] for e in events if e[1] == "validation_source")
    assert "ST-001" in first_reference
    events.clear()
    second = source.request.model_copy(
        update={"description": "Jira import\n" + source.request.description}
    )
    await agent.stories(second)
    second_basis = next(e[3] for e in events if e[1] == "validation_basis")
    assert "Jira import" in second_basis
    assert first_basis != second_basis
    assert first_reference != next(e[3] for e in events if e[1] == "validation_source")
    events.clear()
    agent.runner.generate_structured = AsyncMock(return_value=source.scenarios)
    await agent.scenarios(source)
    scenario_basis = next(
        e[3] for e in events if e[0] == "Scenario Agent" and e[1] == "validation_basis"
    )
    assert "known story ownership" in scenario_basis
    assert "coverage of every story" in scenario_basis
    reference = next(e[3] for e in events if e[1] == "validation_source")
    assert "SC-001 → ST-001" in reference


@pytest.mark.asyncio
async def test_rejected_story_grounding_reports_failed_evidence(monkeypatch):
    events = []
    monkeypatch.setattr(
        "app.agents.workflow_agent.publish_lifecycle_event", lambda *event: events.append(event)
    )
    source = handoff()
    agent = WorkflowAgent(Settings(_env_file=None, organizational_memory_enabled=False))
    agent.requirements_validator = SimpleNamespace(require=AsyncMock())

    async def generate(*args, **kwargs):
        return kwargs["validate"](source.stories)

    agent.runner.generate_structured = generate
    with pytest.raises(ValidationError):
        await agent.stories(
            GenerateRequest(description="A different functionality without the original source")
        )
    assert next(e[2] for e in events if e[1] == "validation_basis") == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["codex", "openai"])
async def test_story_and_scenario_handoffs_preserve_provider(tmp_path, provider):
    source = handoff()
    source.request = GenerateRequest.model_validate(
        source.request.model_dump() | {"llm_model": provider}
    )
    agent = WorkflowAgent(Settings(_env_file=None, organizational_memory_enabled=False))
    agent.requirements_validator = SimpleNamespace(require=AsyncMock())
    agent.runner.generate_structured = AsyncMock(return_value=source.stories)
    await agent.stories(source.request)
    assert agent.runner.generate_structured.call_args.kwargs["llm_model"] == provider
    agent.runner.generate_structured = AsyncMock(return_value=source.scenarios)
    await agent.scenarios(source)
    assert agent.runner.generate_structured.call_args.kwargs["llm_model"] == provider
