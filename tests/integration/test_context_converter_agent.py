import csv
import io
import json

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader

from app.agents.context_converter_agent import ContextConversionError, ContextConverterAgent
from app.agents.test_case_validator import ValidationReport
from app.schemas.models import ExecutionMode, ExportFormat
from app.schemas.models import TestCase as Case
from app.schemas.models import TestCategory as Category
from app.schemas.models import TestDatum as Datum
from app.schemas.models import TestStep as Step
from app.schemas.models import TestSuite as Suite


def approved() -> ValidationReport:
    return ValidationReport(
        passed=True,
        score=100,
        acceptance_criteria_total=1,
        acceptance_criteria_covered=1,
    )


def suite() -> Suite:
    return Suite(
        feature_name="Account lockout",
        test_cases=[
            Case(
                id="TC-001",
                title="Lock after five failures",
                objective="Verify the account lockout business rule",
                category=Category.CRITICAL,
                priority="P0",
                execution_mode=ExecutionMode.MANUAL,
                feasibility_reason="A tester reviews the complete user experience",
                preconditions=["The account is active"],
                steps=[
                    Step(
                        action="Submit an invalid password five times",
                        expected_result="The account is locked after attempt five",
                    )
                ],
                test_data=[Datum(name="password", value="invalid", purpose="Fail sign-in")],
                tags=["security"],
                acceptance_criteria_covered=["BR-1"],
            )
        ],
    )


def test_converter_rejects_suite_that_failed_quality_gate() -> None:
    failed = approved().model_copy(update={"passed": False, "score": 80})

    with pytest.raises(ContextConversionError, match="quality-gate-approved"):
        ContextConverterAgent().convert(suite(), failed, ExportFormat.CSV)


def test_converter_creates_xray_csv_rows_per_step() -> None:
    artifact = ContextConverterAgent().convert(suite(), approved(), ExportFormat.CSV)
    rows = list(csv.DictReader(io.StringIO(artifact.content.decode("utf-8-sig"))))

    assert artifact.filename == "xray-test-cases.csv"
    assert rows[0]["Test Type"] == "Manual"
    assert rows[0]["Action"] == "Submit an invalid password five times"
    assert rows[0]["Requirements"] == "BR-1"


def test_converter_creates_excel_workbook() -> None:
    artifact = ContextConverterAgent().convert(suite(), approved(), ExportFormat.EXCEL)
    sheet = load_workbook(io.BytesIO(artifact.content)).active

    assert artifact.filename.endswith(".xlsx")
    assert sheet["A1"].value == "Test Case Identifier"
    assert sheet["B1"].value == "Scenario Group"
    assert sheet["I2"].value == "Submit an invalid password five times"


def test_converter_exports_paginated_pdf_with_all_test_details() -> None:
    source = suite()
    source.test_cases = [
        source.test_cases[0].model_copy(
            update={
                "id": f"TC-{index:03}",
                "title": f"Unicode £100 & <review> case {index}",
            }
        )
        for index in range(1, 31)
    ]
    source.assumptions = ["Approved environment required"]
    artifact = ContextConverterAgent().convert(source, approved(), ExportFormat.PDF)
    assert artifact.filename == "test-suite.pdf"
    assert artifact.media_type == "application/pdf"
    reader = PdfReader(io.BytesIO(artifact.content))
    assert len(reader.pages) > 1
    text = "\n".join(page.extract_text() for page in reader.pages)
    for case in source.test_cases:
        assert case.id in text
    for expected in [
        "£100",
        "<review>",
        "Expected result",
        "BR-1",
        "invalid",
        "Approved environment required",
        "Page 1",
    ]:
        assert expected in text


def test_pdf_export_requires_quality_gate_approval() -> None:
    with pytest.raises(ContextConversionError, match="quality-gate-approved"):
        ContextConverterAgent().convert(
            suite(), approved().model_copy(update={"passed": False}), ExportFormat.PDF
        )


def test_converter_merges_repeated_manual_case_details_across_step_rows() -> None:
    manual_suite = suite()
    case = manual_suite.test_cases[0].model_copy(
        update={
            "steps": [
                Step(
                    action="Submit an invalid password four times",
                    expected_result="The account remains active after attempt four",
                ),
                Step(
                    action="Submit an invalid password a fifth time",
                    expected_result="The account is locked after attempt five",
                ),
            ]
        }
    )
    manual_suite = manual_suite.model_copy(update={"test_cases": [case]})

    artifact = ContextConverterAgent().convert(manual_suite, approved(), ExportFormat.EXCEL)
    sheet = load_workbook(io.BytesIO(artifact.content)).active

    merged_ranges = {str(cell_range) for cell_range in sheet.merged_cells.ranges}
    assert {"A2:A3", "B2:B3", "C2:C3", "J2:J3", "M2:M3"} <= merged_ranges
    assert not {"H2:H3", "I2:I3", "K2:K3"} & merged_ranges
    assert sheet["A2"].value == "TC-001"
    assert sheet["A3"].value is None
    assert sheet["H2"].value == 1
    assert sheet["H3"].value == 2


def test_converter_creates_xray_json_test_objects() -> None:
    artifact = ContextConverterAgent().convert(suite(), approved(), ExportFormat.JSON)
    tests = json.loads(artifact.content)

    assert tests[0]["testtype"] == "Manual"
    assert tests[0]["fields"]["summary"] == "Lock after five failures"
    assert tests[0]["steps"][0]["result"] == "The account is locked after attempt five"


def test_converter_creates_feature_with_scenario_outline_examples() -> None:
    automated = (
        suite()
        .test_cases[0]
        .model_copy(
            update={
                "execution_mode": ExecutionMode.AUTOMATION,
                "gherkin": """Scenario Outline: Lock account at the configured threshold
  Given an active account
  When invalid sign-in is attempted <attempts> times
  Then the account state is <state>

Examples:
  | attempts | state  |
  | 4        | active |
  | 5        | locked |""",
            }
        )
    )
    automated_suite = suite().model_copy(update={"test_cases": [automated]})

    artifact = ContextConverterAgent().convert(automated_suite, approved(), ExportFormat.FEATURE)
    content = artifact.content.decode()

    assert artifact.filename == "automation-tests.feature"
    assert content.startswith("Feature: Account lockout")
    assert "Scenario Outline:" in content
    assert "Examples:" in content


def test_feature_converter_lifts_shared_given_into_background() -> None:
    first = (
        suite()
        .test_cases[0]
        .model_copy(
            update={
                "execution_mode": ExecutionMode.AUTOMATION,
                "gherkin": (
                    "Scenario: Create quote\n"
                    "  Given an authenticated customer\n"
                    "  When a quote is requested\n"
                    "  Then a quote is returned"
                ),
            }
        )
    )
    second = first.model_copy(
        update={
            "id": "TC-002",
            "title": "Reject invalid quote",
            "gherkin": (
                "Scenario: Reject invalid quote\n"
                "  Given an authenticated customer\n"
                "  When an invalid quote is requested\n"
                "  Then a validation error is returned"
            ),
        }
    )
    automated_suite = suite().model_copy(update={"test_cases": [first, second]})

    artifact = ContextConverterAgent().convert(automated_suite, approved(), ExportFormat.FEATURE)
    content = artifact.content.decode()

    assert "Background:\n  Given an authenticated customer" in content
    assert content.count("Given an authenticated customer") == 1
    assert content.count("Scenario:") == 2


def test_feature_converter_rejects_outline_without_examples() -> None:
    automated = (
        suite()
        .test_cases[0]
        .model_copy(
            update={
                "execution_mode": ExecutionMode.AUTOMATION,
                "gherkin": "Scenario Outline: Incomplete parameterized scenario",
            }
        )
    )

    with pytest.raises(ContextConversionError, match="missing an Examples table"):
        ContextConverterAgent().convert(
            suite().model_copy(update={"test_cases": [automated]}),
            approved(),
            ExportFormat.FEATURE,
        )


@pytest.mark.parametrize(
    "format", [ExportFormat.EXCEL, ExportFormat.PDF, ExportFormat.CSV, ExportFormat.JSON]
)
@pytest.mark.parametrize("mixed", [False, True])
def test_automation_cannot_be_converted_to_manual_documents(format, mixed):
    source = suite()
    automated = source.test_cases[0].model_copy(
        update={
            "id": "AUTO-1",
            "execution_mode": ExecutionMode.AUTOMATION,
            "gherkin": "Scenario: Lock\n Given an active account\n Then the account is locked",
        }
    )
    source.test_cases = [*source.test_cases, automated] if mixed else [automated]
    with pytest.raises(ContextConversionError, match=".feature or .cs"):
        ContextConverterAgent().convert(source, approved(), format)
