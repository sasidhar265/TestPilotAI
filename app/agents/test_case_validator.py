import re
from enum import StrEnum

from pydantic import BaseModel, Field

from app.agents import AgentKind, FunctionalAgentDescriptor
from app.agents.validation_evidence import fingerprint, functionality, labels
from app.core.observability import publish_lifecycle_event
from app.schemas.models import ExecutionMode, GenerateRequest, TestCase, TestSuite


class ValidationSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class ValidationDimension(StrEnum):
    COVERAGE = "coverage"
    TRACEABILITY = "traceability"
    DUPLICATES = "duplicates"
    CLARITY = "clarity"
    EXPECTED_RESULTS = "expected-results"
    EXECUTION_MODE = "execution-mode"
    BDD_STRUCTURE = "bdd-structure"


class ValidationFinding(BaseModel):
    dimension: ValidationDimension
    severity: ValidationSeverity
    message: str
    test_case_ids: list[str] = Field(default_factory=list)
    acceptance_criterion: str | None = None


class ValidationReport(BaseModel):
    passed: bool
    score: int = Field(ge=0, le=100)
    acceptance_criteria_total: int
    acceptance_criteria_covered: int
    findings: list[ValidationFinding] = Field(default_factory=list)


_AC_LINE = re.compile(
    r"^\s*(?:[-*]\s*)?((?:AC|BR)[-_ ]?\d+|(?:acceptance criterion|business rule)\s*\d*)"
    r"\s*[:.)-]\s*(.+)$",
    re.IGNORECASE,
)
_VAGUE = re.compile(
    r"\b(?:works?|correct(?:ly)?|appropriate(?:ly)?|proper(?:ly)?|successful(?:ly)?|"
    r"as expected|user-friendly|fast|quickly)\b",
    re.IGNORECASE,
)
_SPACE = re.compile(r"[^a-z0-9]+")
_EXPECTED_RESULT_FILLER = {
    "a",
    "an",
    "as",
    "be",
    "is",
    "it",
    "should",
    "the",
    "then",
    "to",
}


def _normal(value: str) -> str:
    return _SPACE.sub(" ", value.casefold()).strip()


def _is_only_vague_expected_result(value: str) -> bool:
    """Reject placeholder outcomes without penalizing an otherwise observable result."""
    if not _VAGUE.search(value):
        return False
    remainder = _normal(_VAGUE.sub(" ", value))
    meaningful_words = [word for word in remainder.split() if word not in _EXPECTED_RESULT_FILLER]
    return len(meaningful_words) < 2


def _criteria(description: str) -> list[str]:
    criteria: list[str] = []
    for line in description.splitlines():
        match = _AC_LINE.match(line)
        if match:
            label = match.group(1).strip()
            criteria.append(f"{label}: {match.group(2).strip()}")
    return criteria


def _same_scenario(left: TestCase, right: TestCase) -> bool:
    # A manual case and its automation counterpart intentionally validate the same
    # business behavior through different execution modes. Only flag duplicates
    # within the same specialist output.
    if left.execution_mode != right.execution_mode:
        return False
    left_title, right_title = _normal(left.title), _normal(right.title)
    left_objective, right_objective = _normal(left.objective), _normal(right.objective)
    return (
        left_title == right_title
        or left_objective == right_objective
        or bool(left_title and right_title and set(left_title.split()) == set(right_title.split()))
    )


class TestCaseValidatorAgent:
    """Independent, deterministic quality gate for a generated test suite."""

    descriptor = FunctionalAgentDescriptor(
        id="test-case-validator-agent",
        name="Test Case Validator",
        kind=AgentKind.VALIDATOR,
        purpose="Independently assess generated test cases before they are stored or published.",
        runtime="local-deterministic",
        capabilities=(
            "business-rule-coverage",
            "traceability",
            "duplicates",
            "clarity",
            "expected-results",
            "execution-mode",
            "bdd-structure",
        ),
        instruction_file=".github/agents/quality-gate.agent.md",
    )

    def validate(
        self,
        request: GenerateRequest,
        suite: TestSuite,
        expected_mode: ExecutionMode | None = None,
    ) -> ValidationReport:
        findings: list[ValidationFinding] = []
        criteria = _criteria(request.description)
        mappings: dict[str, set[str]] = {}

        for case in suite.test_cases:
            if expected_mode is not None and case.execution_mode != expected_mode:
                findings.append(
                    ValidationFinding(
                        dimension=ValidationDimension.EXECUTION_MODE,
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Case must be classified as {expected_mode.value} for this "
                            "specialist route."
                        ),
                        test_case_ids=[case.id],
                    )
                )
            if case.execution_mode == ExecutionMode.AUTOMATION and case.gherkin:
                step_keywords = [
                    line.strip().split(maxsplit=1)[0]
                    for line in case.gherkin.splitlines()
                    if line.strip().startswith(("Given ", "When ", "Then ", "And ", "But "))
                ]
                required = {"Given", "When", "Then"}
                if len(step_keywords) > 4 or not required.issubset(step_keywords):
                    findings.append(
                        ValidationFinding(
                            dimension=ValidationDimension.BDD_STRUCTURE,
                            severity=ValidationSeverity.ERROR,
                            message=(
                                "Automation Gherkin must contain Given, When, and Then and no "
                                "more than four executable step lines."
                            ),
                            test_case_ids=[case.id],
                        )
                    )
                long_steps = [
                    line.strip()
                    for line in case.gherkin.splitlines()
                    if line.strip().startswith(("Given ", "When ", "Then ", "And ", "But "))
                    and len(line.strip().split(maxsplit=1)[1]) > 100
                ]
                if long_steps:
                    findings.append(
                        ValidationFinding(
                            dimension=ValidationDimension.BDD_STRUCTURE,
                            severity=ValidationSeverity.ERROR,
                            message=(
                                "Automation Gherkin step text must not exceed 100 characters; "
                                "move detail to test data or Examples."
                            ),
                            test_case_ids=[case.id],
                        )
                    )
            if not case.acceptance_criteria_covered:
                findings.append(
                    ValidationFinding(
                        dimension=ValidationDimension.TRACEABILITY,
                        severity=ValidationSeverity.WARNING,
                        message="Test case has no acceptance-criterion mapping.",
                        test_case_ids=[case.id],
                    )
                )
            for mapping in case.acceptance_criteria_covered:
                mappings.setdefault(_normal(mapping), set()).add(case.id)

            vague_fields = [
                name
                for name, value in (("title", case.title), ("objective", case.objective))
                if _VAGUE.search(value)
            ]
            if vague_fields:
                findings.append(
                    ValidationFinding(
                        dimension=ValidationDimension.CLARITY,
                        severity=ValidationSeverity.WARNING,
                        message=f"Vague wording found in {', '.join(vague_fields)}.",
                        test_case_ids=[case.id],
                    )
                )

            for index, step in enumerate(case.steps, start=1):
                expected = _normal(step.expected_result)
                if _is_only_vague_expected_result(step.expected_result) or expected == _normal(
                    step.action
                ):
                    findings.append(
                        ValidationFinding(
                            dimension=ValidationDimension.EXPECTED_RESULTS,
                            severity=ValidationSeverity.ERROR,
                            message=f"Step {index} needs a specific, observable expected result.",
                            test_case_ids=[case.id],
                        )
                    )

        for index, case in enumerate(suite.test_cases):
            for other in suite.test_cases[index + 1 :]:
                if _same_scenario(case, other):
                    findings.append(
                        ValidationFinding(
                            dimension=ValidationDimension.DUPLICATES,
                            severity=ValidationSeverity.ERROR,
                            message="Test cases appear to describe the same scenario.",
                            test_case_ids=[case.id, other.id],
                        )
                    )

        covered = 0
        for criterion in criteria:
            normalized = _normal(criterion)
            label = _normal(criterion.split(":", 1)[0])
            matched = any(
                key == normalized or key == label or key in normalized or normalized in key
                for key in mappings
            )
            if matched:
                covered += 1
            else:
                findings.append(
                    ValidationFinding(
                        dimension=ValidationDimension.COVERAGE,
                        severity=ValidationSeverity.ERROR,
                        message="Acceptance criterion is not covered by any test case.",
                        acceptance_criterion=criterion,
                    )
                )

        errors = sum(item.severity == ValidationSeverity.ERROR for item in findings)
        warnings = len(findings) - errors
        score = max(0, 100 - errors * 15 - warnings * 5)
        report = ValidationReport(
            passed=errors == 0,
            score=score,
            acceptance_criteria_total=len(criteria),
            acceptance_criteria_covered=covered,
            findings=findings,
        )
        agent = "Quality Gate" if expected_mode is None else f"Quality Gate · {expected_mode.value}"
        dimensions = sorted({item.dimension.value for item in findings})
        detail = (" Findings in: " + ", ".join(dimensions) + ".") if dimensions else ""
        affected = sorted({identifier for item in findings for identifier in item.test_case_ids})
        if affected:
            detail += " Affected cases: " + labels(affected) + "."
        publish_lifecycle_event(
            agent,
            "validation_basis",
            "passed" if report.passed else "failed",
            functionality(request) + f" Suite: {suite.feature_name}. "
            f"Validated {len(suite.test_cases)} cases; "
            f"Design validation {'passed' if report.passed else 'failed'} because {errors} "
            f"blocking errors were found; {warnings} warnings remain. "
            f"Criterion mappings: {covered}/{len(criteria)} recognized criteria covered. "
            "Checks include duplicate scenarios, criterion mappings, vague titles/objectives, "
            "and observable expected results. "
            + (
                "Specialist execution-mode matching checked. "
                if expected_mode
                else "Specialist execution-mode matching not requested. "
            )
            + (
                "Given/When/Then structure and step limits checked for automation Gherkin. "
                if any(
                    c.execution_mode == ExecutionMode.AUTOMATION and c.gherkin
                    for c in suite.test_cases
                )
                else "Gherkin structure check not applicable: no automation Gherkin supplied. "
            )
            + (
                "No labelled AC/BR criteria were recognized; coverage is not established. "
                if not criteria
                else ""
            )
            + "This is a design check, not a test execution or business approval."
            + detail,
        )
        publish_lifecycle_event(
            agent,
            "validation_source",
            "info",
            f"Reference: request {fingerprint(request)}; suite {fingerprint(suite)} "
            f"({suite.feature_name}). Cases: "
            + labels([f"{case.id}: {case.title}" for case in suite.test_cases])
            + ". "
            + f"Labelled criteria: {labels(criteria) or 'none recognized'}. "
            + "The current generation request and its labelled AC/BR criteria, "
            "compared with generated case mappings and steps. Rules: the deterministic "
            "Test Case Validator (coverage, traceability, duplicates, clarity, expected results, "
            "execution mode and BDD structure). "
            "No external knowledge source is consulted by this check.",
        )
        publish_lifecycle_event(
            "Quality Gate",
            "validate_suite",
            "passed" if report.passed else "failed",
            f"Validated {len(suite.test_cases)} cases: score {score}/100, "
            f"{errors} errors and {warnings} warnings.",
        )
        return report
