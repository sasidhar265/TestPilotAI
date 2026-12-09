"""Fail-closed business alignment assessment against server-owned approved sources."""

import hashlib
import json
from datetime import UTC, date, datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agents import AgentKind, FunctionalAgentDescriptor
from app.agents.agent_instructions import load_agent_instructions, load_profile_instructions
from app.agents.runner import StructuredAgentDefinition
from app.agents.validation_evidence import functionality, labels
from app.core.config import Settings, get_settings
from app.core.observability import publish_lifecycle_event
from app.schemas.models import GenerateRequest
from app.services.domain_profiles import baseline_bytes
from app.services.uploaded_brd import verify_brd_receipt
from app.services.workspace_policy import apply_rules


class BusinessSource(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=300)
    status: Literal["draft", "approved", "retired"]
    approved_by: str = Field(max_length=200)
    effective_from: date
    expires_on: date | None
    content: str = Field(min_length=10, max_length=50000)

    @model_validator(mode="after")
    def approval_metadata(self) -> "BusinessSource":
        if self.status == "approved" and len(self.approved_by) < 2:
            raise ValueError("Approved sources require an accountable reviewer")
        if self.expires_on and self.expires_on < self.effective_from:
            raise ValueError("Source expiry precedes its effective date")
        return self


class BusinessBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[BusinessSource] = Field(max_length=100)

    @model_validator(mode="after")
    def unique_sources(self) -> "BusinessBaseline":
        if len({s.id for s in self.sources}) != len(self.sources):
            raise ValueError("Business source IDs must be unique")
        return self


class Evidence(BaseModel):
    source_id: str
    quote: str = Field(min_length=10, max_length=3000)


class RequirementFinding(BaseModel):
    requirement_id: str
    status: Literal["aligned", "conflict", "needs_clarification", "out_of_scope"]
    reason: str = Field(min_length=10, max_length=3000)
    suggested_change: str = Field(max_length=3000)
    evidence: list[Evidence] = Field(max_length=20)


class AlignmentAssessment(BaseModel):
    findings: list[RequirementFinding] = Field(min_length=1, max_length=1000)


class RequirementsReport(BaseModel):
    status: Literal["aligned", "blocked"]
    message: str
    request_fingerprint: str
    baseline_fingerprint: str
    assessed_at: str
    sources: list[dict[str, str]]
    findings: list[RequirementFinding]
    requirements: dict[str, str]
    regulatory_compliance: Literal["not_assessed"] = "not_assessed"


class RequirementsBlocked(HTTPException):
    def __init__(self, report: RequirementsReport):
        self.report = report
        super().__init__(
            422,
            detail={
                "code": "REQUIREMENTS_NOT_ALIGNED",
                "message": report.message,
                "requirements_validation": report.model_dump(mode="json"),
            },
        )


class RequirementsValidationAgent:
    descriptor = FunctionalAgentDescriptor(
        id="requirements-validation-agent",
        name="Requirements Validation Agent",
        kind=AgentKind.VALIDATOR,
        purpose="Gate generation and execution on approved business alignment.",
        runtime="configured-ai-providers-with-deterministic-evidence-gate",
        capabilities=(
            "business-alignment",
            "source-citations",
            "conflict-detection",
            "fail-closed-gate",
        ),
        instruction_file=".github/agents/requirements-validation.agent.md",
    )

    def __init__(self, settings: Settings | None = None):
        from app.agents.artifact_runner import ArtifactGenerationRunner

        self.settings = settings or get_settings()
        self.runner = ArtifactGenerationRunner(self.settings)

    async def assess(self, request: GenerateRequest) -> RequirementsReport:
        from app.services.website_inspection import verified_website_source

        # Supplied rules are candidate requirements, never approval evidence.
        fingerprint = hashlib.sha256(request.model_dump_json().encode()).hexdigest()
        baseline_fingerprint = "unavailable"
        source_metadata: list[dict[str, str]] = []
        units: dict[str, str] = {}

        def report(
            message: str, findings: list[RequirementFinding] | None = None
        ) -> RequirementsReport:
            result = RequirementsReport(
                status="blocked",
                message=message,
                request_fingerprint=fingerprint,
                baseline_fingerprint=baseline_fingerprint,
                assessed_at=datetime.now(UTC).isoformat(),
                sources=source_metadata,
                findings=findings or [],
                requirements=units,
            )
            return result

        publish_lifecycle_event(
            "Requirements Validation Agent",
            "business_alignment",
            "running",
            "Checking requirements against approved business sources.",
        )
        try:
            request = apply_rules(request, self.settings)
            fingerprint = hashlib.sha256(request.model_dump_json().encode()).hexdigest()
            chunks = [line.strip() for line in request.description.splitlines() if line.strip()]
            chunks.extend(f"{rule.id}: {rule.description}" for rule in request.business_rules)
            if request.additional_context.strip():
                chunks.append(request.additional_context.strip())
            units = {f"REQ-{index:03d}": text for index, text in enumerate(chunks, 1)}
            if request.website_source_text or request.website_source_receipt:
                text = request.website_source_text or ""
                if (
                    not text
                    or text not in request.description
                    or not verified_website_source(
                        text, request.website_source_receipt or "", self.settings
                    )
                ):
                    return report("Website source verification failed. Inspect the website again.")
            if len(units) > 1000:
                return report(
                    "Requirements blocked: split this source into at most 1,000 lines and rules."
                )
            raw = baseline_bytes(self.settings)
            if len(raw) > 500_000:
                return report("Requirements blocked: approved business baseline exceeds 500 KB.")
            baseline_fingerprint = hashlib.sha256(raw).hexdigest()
            baseline = BusinessBaseline.model_validate_json(raw)
            today = datetime.now(UTC).date()
            sources = [
                s
                for s in baseline.sources
                if s.status == "approved"
                and s.effective_from <= today
                and (s.expires_on is None or s.expires_on >= today)
            ]
            source_metadata = [
                {"id": s.id, "version": s.version, "title": s.title, "approved_by": s.approved_by}
                for s in sources
            ]
            if not sources:
                if request.website_source_text:
                    source_metadata = [
                        {
                            "id": "INSPECTED-WEBSITE",
                            "title": "Reviewed website observations for this workflow",
                            "status": "observed_only",
                            "fingerprint": hashlib.sha256(
                                request.website_source_text.encode()
                            ).hexdigest(),
                        }
                    ]
                    result = report(
                        "Website observations verified as this workflow's source. "
                        "Expected business behavior requires owner review; business approval "
                        "and regulatory compliance were not assessed."
                    )
                    result.status = "aligned"
                    return result
                if request.uploaded_brd_receipt or request.uploaded_brd_text:
                    document = request.uploaded_brd_text or ""
                    if (
                        not request.uploaded_brd_receipt
                        or document not in request.description
                        or not verify_brd_receipt(
                            document, request.uploaded_brd_receipt, self.settings
                        )
                    ):
                        return report(
                            "Requirements blocked: uploaded BRD verification failed. "
                            "Upload the document again."
                        )
                    source_metadata = [
                        {
                            "id": "UPLOADED-BRD",
                            "title": "Uploaded BRD for this workflow",
                            "status": "user_provided",
                            "fingerprint": hashlib.sha256(document.encode()).hexdigest(),
                        }
                    ]
                    result = report(
                        "Uploaded BRD verified as this workflow's source. Business approval and "
                        "regulatory compliance were not assessed."
                    )
                    result.status = "aligned"
                    return result
                return report(
                    "Requirements blocked: no effective approved business sources are configured. "
                    "Upload a readable BRD for this workflow, or have the business owner "
                    "approve and populate the requirements baseline."
                )
            instructions = load_agent_instructions("requirements-validation")
            context = load_profile_instructions(self.settings.agent_profile, settings=self.settings)
            prompt = json.dumps(
                {
                    "requirements": units,
                    "approved_sources": [s.model_dump(mode="json") for s in sources],
                    "domain_reference_only": context,
                },
                ensure_ascii=False,
            )
            assessment = await self.runner.generate_structured(
                StructuredAgentDefinition(
                    AlignmentAssessment,
                    "Requirements analysis timed out.",
                    "No requirements assessment returned.",
                    "Invalid requirements assessment.",
                ),
                instructions=instructions,
                llm_model=request.llm_model,
                prompt=prompt,
            )
            # Check completeness and citations independently of model judgments.
            identifiers = [finding.requirement_id for finding in assessment.findings]
            if len(identifiers) != len(units) or set(identifiers) != set(units):
                return report(
                    "Requirements blocked: analysis must assess every requirement exactly once."
                )
            source_map = {s.id: s.content for s in sources}
            for finding in assessment.findings:
                if finding.status in {"aligned", "conflict"} and not finding.evidence:
                    return report(
                        "Requirements blocked: analysis lacks verifiable business evidence."
                    )
                for evidence in finding.evidence:
                    if evidence.source_id not in source_map or " ".join(
                        evidence.quote.split()
                    ) not in " ".join(source_map[evidence.source_id].split()):
                        return report(
                            "Requirements blocked: a source citation could not be verified."
                        )
            # Reject approval if the baseline changed while analysis was in flight.
            if baseline_bytes(self.settings) != raw:
                return report(
                    "Requirements blocked: the baseline changed during analysis. Validate again."
                )
            result = report(
                "Requirements blocked: resolve the business-alignment findings before continuing.",
                assessment.findings,
            )
            if all(f.status == "aligned" for f in assessment.findings):
                result.status = "aligned"
                result.message = (
                    "Requirements align with the approved business sources. "
                    "Regulatory compliance is not assessed."
                )
            return result
        except Exception:
            # Never permit provider, configuration or parsing failures to become an approval.
            return report(
                "Requirements blocked: validation could not be completed. "
                "Check the business baseline and provider availability, then retry."
            )

    async def require(self, request: GenerateRequest) -> RequirementsReport:
        report = await self.assess(request)
        uploaded = any(s.get("id") == "UPLOADED-BRD" for s in report.sources)
        website = any(s.get("id") == "INSPECTED-WEBSITE" for s in report.sources)
        aligned = report.status == "aligned"
        outcomes = {
            status: sum(f.status == status for f in report.findings)
            for status in ("aligned", "conflict", "needs_clarification", "out_of_scope")
        }
        basis = functionality(request) + " " + report.message
        if report.findings:
            basis += (
                " Assessment outcomes: "
                + ", ".join(f"{status}: {count}" for status, count in outcomes.items() if count)
                + "."
            )
            unresolved = [
                f"{f.requirement_id}: {f.reason}" for f in report.findings if f.status != "aligned"
            ]
            if unresolved:
                basis += " Findings: " + labels(unresolved) + "."
        if aligned and website:
            basis += (
                " Checked the server-issued website receipt and unchanged observations. "
                "This verifies extraction, not expected business behavior or business approval."
            )
        elif aligned and not uploaded:
            basis += (
                f" Assessed {len(report.requirements)} requirement units; every unit was aligned. "
                "Checked source approval and effective dates, complete requirement coverage, "
                "exact source quotations, and that the baseline did not change during assessment."
            )
        elif aligned:
            basis += (
                " Checked the server-issued document receipt and that the uploaded text is "
                "included in this request. This verifies the source, not business-rule alignment."
            )
        publish_lifecycle_event(
            "Requirements Validation Agent",
            "validation_basis",
            "passed" if aligned else "failed",
            basis,
        )
        cited = {e.source_id for f in report.findings for e in f.evidence}
        for source in report.sources:
            if website:
                reference = (
                    f"{source['title']} · Observed website HTML · SHA-256 "
                    f"{source.get('fingerprint', 'unavailable')} · Business approval not assessed."
                )
            elif uploaded:
                reference = (
                    f"{source['title']} · User-provided BRD · SHA-256 "
                    f"{source.get('fingerprint', 'unavailable')} · Business approval not assessed."
                )
            else:
                reference = (
                    f"{source['id']} · {source['title']} · Version {source['version']} · "
                    f"Approved by {source['approved_by']} · "
                    + (
                        "Cited in assessment."
                        if source["id"] in cited
                        else "Available baseline source; not cited."
                    )
                )
            linked = [
                f.requirement_id
                for f in report.findings
                if any(e.source_id == source["id"] for e in f.evidence)
            ]
            reference += (
                f" Request {report.request_fingerprint[:12]}; "
                f"baseline {report.baseline_fingerprint[:12]}."
            )
            if linked:
                reference += " Supports: " + labels(linked) + "."
            elif uploaded or website:
                reference += f" Source for {len(report.requirements)} requirement units."
            publish_lifecycle_event(
                "Requirements Validation Agent",
                "validation_source",
                "info",
                reference,
            )
        if not report.sources:
            publish_lifecycle_event(
                "Requirements Validation Agent",
                "validation_source",
                "info",
                "No effective approved source or verified uploaded BRD was available.",
            )
        publish_lifecycle_event(
            "Requirements Validation Agent",
            "business_alignment",
            "success" if report.status == "aligned" else "failed",
            report.message,
        )
        if report.status != "aligned":
            raise RequirementsBlocked(report)
        return report
