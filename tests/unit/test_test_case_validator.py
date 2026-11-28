from app.agents.test_case_validator import (
    TestCaseValidatorAgent as Validator,
)
from app.agents.test_case_validator import (
    ValidationDimension,
)
from app.schemas.models import (
    ExecutionMode,
    GenerateRequest,
)
from app.schemas.models import (
    TestCase as Case,
)
from app.schemas.models import (
    TestCategory as Category,
)
from app.schemas.models import (
    TestStep as Step,
)
from app.schemas.models import (
    TestSuite as Suite,
)


def case(case_id: str, title: str, objective: str, criterion: str, expected: str) -> Case:
    return Case(
        id=case_id,
        title=title,
        objective=objective,
        category=Category.CRITICAL,
        priority="P0",
        execution_mode=ExecutionMode.AUTOMATION,
        feasibility_reason="The result is observable through a stable interface.",
        steps=[Step(action="submit the request", expected_result=expected)],
        acceptance_criteria_covered=[criterion] if criterion else [],
    )


def test_validator_passes_complete_traceable_suite() -> None:
    request = GenerateRequest(
        description="""Password reset requirements
AC-1: An expired link is rejected
AC-2: A valid link opens the reset form"""
    )
    suite = Suite(
        feature_name="Reset",
        test_cases=[
            case(
                "TC-001",
                "Reject expired reset link",
                "Verify expired link rejection",
                "AC-1",
                "An expired-link message is displayed",
            ),
            case(
                "TC-002",
                "Open valid reset link",
                "Verify the reset form opens",
                "AC-2",
                "The reset form is displayed",
            ),
        ],
    )

    report = Validator().validate(request, suite)

    assert report.passed
    assert report.score == 100
    assert report.acceptance_criteria_covered == 2


def test_validator_reports_uncovered_duplicate_vague_and_unobservable_results() -> None:
    request = GenerateRequest(
        description="""Password reset requirements
AC-1: An expired link is rejected
AC-2: A valid link opens the reset form"""
    )
    suite = Suite(
        feature_name="Reset",
        test_cases=[
            case(
                "TC-001",
                "Reset works correctly",
                "Verify reset works",
                "AC-1",
                "It works correctly",
            ),
            case("TC-002", "correctly works reset", "Verify reset works", "", "submit the request"),
        ],
    )

    report = Validator().validate(request, suite)
    dimensions = {finding.dimension for finding in report.findings}

    assert not report.passed
    assert report.acceptance_criteria_total == 2
    assert report.acceptance_criteria_covered == 1
    assert {
        ValidationDimension.COVERAGE,
        ValidationDimension.TRACEABILITY,
        ValidationDimension.DUPLICATES,
        ValidationDimension.CLARITY,
        ValidationDimension.EXPECTED_RESULTS,
    } <= dimensions


def test_validator_allows_observable_result_with_successfully_qualifier() -> None:
    request = GenerateRequest(description="AC-1: Valid credentials open the dashboard")
    suite = Suite(
        feature_name="Sign in",
        test_cases=[
            case(
                "TC-001",
                "Open dashboard with valid credentials",
                "Verify the authenticated landing page",
                "AC-1",
                "The user is successfully redirected to the account dashboard",
            )
        ],
    )

    report = Validator().validate(request, suite)

    assert report.passed
    assert not any(
        finding.dimension == ValidationDimension.EXPECTED_RESULTS for finding in report.findings
    )


def test_validator_allows_manual_and_automation_counterparts() -> None:
    request = GenerateRequest(description="AC-1: An expired link is rejected")
    automated = case(
        "TC-001",
        "Reject expired reset link",
        "Verify expired link rejection",
        "AC-1",
        "An expired-link message is displayed",
    )
    manual = automated.model_copy(update={"id": "TC-002", "execution_mode": ExecutionMode.MANUAL})

    report = Validator().validate(
        request,
        Suite(feature_name="Reset", test_cases=[automated, manual]),
    )

    assert report.passed
    assert not any(
        finding.dimension == ValidationDimension.DUPLICATES for finding in report.findings
    )


def test_free_form_requirements_still_check_case_traceability() -> None:
    request = GenerateRequest(description="Users need a secure password reset journey.")
    suite = Suite(
        feature_name="Reset",
        test_cases=[
            case(
                "TC-001", "Open reset form", "Verify reset form", "", "The reset form is displayed"
            ),
        ],
    )

    report = Validator().validate(request, suite)

    assert report.acceptance_criteria_total == 0
    assert any(item.dimension == ValidationDimension.TRACEABILITY for item in report.findings)


def test_manual_quality_gate_checks_business_rules_and_execution_mode() -> None:
    request = GenerateRequest(
        description="""Account lockout
BR-1: Lock the account after five failed sign-in attempts""",
        generation_target="manual",
    )
    suite = Suite(
        feature_name="Account lockout",
        test_cases=[
            case(
                "TC-001",
                "Inspect account lockout",
                "Verify the lockout threshold",
                "",
                "The account is locked after the fifth failed attempt",
            )
        ],
    )

    report = Validator().validate(request, suite, expected_mode=ExecutionMode.MANUAL)
    dimensions = {finding.dimension for finding in report.findings}

    assert not report.passed
    assert ValidationDimension.COVERAGE in dimensions
    assert ValidationDimension.EXECUTION_MODE in dimensions


def test_validator_rejects_automation_gherkin_with_more_than_four_steps() -> None:
    automated = case(
        "TC-001", "Create quote", "Verify quote creation", "BR-001", "A quote is returned"
    ).model_copy(
        update={
            "gherkin": """Scenario: Create quote
  Given an authenticated consumer
  And a valid vehicle
  When a quotation is requested
  And the product rules are retrieved
  Then a generated quote is returned"""
        }
    )

    report = Validator().validate(
        GenerateRequest(description="BR-001: Create a quotation"),
        Suite(feature_name="Quotation", test_cases=[automated]),
        expected_mode=ExecutionMode.AUTOMATION,
    )

    assert not report.passed
    assert any(
        finding.dimension == ValidationDimension.BDD_STRUCTURE for finding in report.findings
    )


def test_validator_rejects_overlong_gherkin_step_text() -> None:
    automated = case(
        "TC-001", "Create quote", "Verify quote creation", "BR-001", "A quote is returned"
    ).model_copy(
        update={
            "gherkin": "\n".join(
                [
                    "Scenario: Create quote",
                    "  Given " + "an authenticated consumer with valid quotation data " * 3,
                    "  When the quotation request is submitted",
                    "  Then a generated quote is returned",
                ]
            )
        }
    )

    report = Validator().validate(
        GenerateRequest(description="BR-001: Create a quotation"),
        Suite(feature_name="Quotation", test_cases=[automated]),
        expected_mode=ExecutionMode.AUTOMATION,
    )

    assert not report.passed
    assert any("100 characters" in finding.message for finding in report.findings)


def test_validation_basis_does_not_invent_coverage_or_execution(monkeypatch):
    events = []
    monkeypatch.setattr(
        "app.agents.test_case_validator.publish_lifecycle_event",
        lambda *event: events.append(event),
    )
    report = Validator().validate(
        GenerateRequest(description="Verify quotation creation behavior"),
        Suite(
            feature_name="Quotation",
            test_cases=[
                case("TC-001", "Create quote", "Verify quote creation", "", "A quote is returned")
            ],
        ),
    )
    assert report.passed
    basis = next(e[3] for e in events if e[1] == "validation_basis")
    assert "1 warnings remain" in basis
    assert "coverage is not established" in basis
    assert "not a test execution" in basis
    assert "Gherkin structure check not applicable" in basis


def test_quality_evidence_changes_with_functionality_and_keeps_specialists_separate(monkeypatch):
    events = []
    monkeypatch.setattr(
        "app.agents.test_case_validator.publish_lifecycle_event",
        lambda *event: events.append(event),
    )
    validator = Validator()
    first = Suite(
        feature_name="Password reset",
        test_cases=[
            case(
                "TC-001",
                "Expired reset link",
                "Reject expired link",
                "AC-1",
                "HTTP 410 is returned",
            )
        ],
    )
    validator.validate(
        GenerateRequest(description="Password reset\nAC-1: Reject expired links"),
        first,
        ExecutionMode.AUTOMATION,
    )
    first_basis = next(e for e in events if e[1] == "validation_basis")
    assert first_basis[0] == "Quality Gate · automation"
    assert "Password reset" in first_basis[3]
    assert "TC-001: Expired reset link" in next(e[3] for e in events if e[1] == "validation_source")
    events.clear()
    second = Suite(
        feature_name="Invoice export",
        test_cases=[
            case(
                "TC-002",
                "Export invoice",
                "Export invoice rows",
                "AC-2",
                "CSV contains invoice rows",
            ).model_copy(update={"execution_mode": ExecutionMode.MANUAL})
        ],
    )
    validator.validate(
        GenerateRequest(description="Invoice export\nAC-2: Export invoice rows"),
        second,
        ExecutionMode.MANUAL,
    )
    second_basis = next(e for e in events if e[1] == "validation_basis")
    assert second_basis[0] == "Quality Gate · manual"
    assert "Invoice export" in second_basis[3]
    assert "Password reset" not in second_basis[3]
    assert first_basis[3] != second_basis[3]
