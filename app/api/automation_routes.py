"""HTTP coordination and evidence recording for the configured ReqnRoll project."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.agents.automation_execution_agent import AutomationExecutionAgent, AutomationExecutionError
from app.core.config import Settings, get_settings
from app.core.observability import (
    generation_cancellations,
    lifecycle_events,
    publish_lifecycle_event,
    request_id_context,
)
from app.schemas.models import AutomationRunReport, AutomationRunRequest
from app.services.dashboard import DashboardStore

router = APIRouter()


_automation_run_lock = asyncio.Lock()


@router.post("/api/automation/run", response_model=AutomationRunReport)
async def run_automation(
    request: AutomationRunRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AutomationRunReport:
    return await run_configured_bdd(request, settings)


async def run_configured_bdd(
    request: AutomationRunRequest, settings: Settings, scope: str = "repository-checks"
) -> AutomationRunReport:
    if _automation_run_lock.locked():
        message = (
            "A repository BDD run is already in progress"
            if scope == "repository-checks"
            else "A BDD run is already in progress"
        )
        raise HTTPException(409, message)
    async with _automation_run_lock:
        return await _run_automation(request, settings, scope)


async def _run_automation(
    request: AutomationRunRequest, settings: Settings, scope: str = "repository-checks"
) -> AutomationRunReport:
    """Run only the repository-approved C# BDD automation project."""
    dashboard = DashboardStore(settings.organizational_memory_path)
    run_id = dashboard.start(scope.replace("-", "_"))
    request_id = request_id_context.get()
    lifecycle_events.start(request_id)
    generation_cancellations.register(request_id, "repository_bdd_execution")
    final_status = "error"
    final_details: dict[str, object] = {"results_available": False}
    final_summary = "Automation execution ended unexpectedly; inspect server logs."
    try:
        report = await AutomationExecutionAgent(settings).run(request)
        execution_scope = "production-smoke" if settings.is_production else scope
        report = report.model_copy(update={"execution_scope": execution_scope})
        final_status = report.status
        final_details = report.model_dump()
        final_summary = (
            f"Automation run {report.status}: {report.passed} passed, "
            f"{report.failed} failed, {report.skipped} skipped."
        )
        return report
    except AutomationExecutionError as error:
        final_details = {
            "error": str(error),
            "output": error.output,
            "results_available": False,
        }
        final_summary = str(error)
        raise HTTPException(status_code=422, detail=str(error)) from error
    except asyncio.CancelledError as error:
        final_status = "cancelled"
        final_details = {
            "error": "BDD execution cancelled by the user.",
            "results_available": False,
        }
        final_summary = "BDD execution cancelled; runner processes stopped."
        raise HTTPException(499, "BDD execution cancelled.") from error
    finally:
        # Persist only after the terminal event exists, so history and live activity agree.
        publish_lifecycle_event(
            "Automation Execution Agent", "run_csharp_bdd_suite", final_status, final_summary
        )
        dashboard.finish(run_id, final_status, final_details)
        generation_cancellations.unregister(request_id)
        lifecycle_events.complete(request_id)
