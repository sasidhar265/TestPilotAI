Feature: Understand the requested task outcome
  The orchestrator selects an artifact from the input instead of always generating stories.

  Scenario Outline: <caseId> - Select the requested artifact semantically
    Given the Quality Lifecycle Studio is available
    When I interpret the "<fixture>" task prompt
    Then the response status is 200
    And the selected task workflow is "<workflow>"

    Examples:
      | caseId        | fixture              | workflow          |
      | TC-INTENT-001 | framework-paraphrase | website-framework |
      | TC-INTENT-002 | test-cases           | test-cases        |

  Scenario: TC-INTENT-003 - Ask what to produce for a bare requirement
    Given the Quality Lifecycle Studio is available
    When I interpret the "ambiguous" task prompt
    Then the response status is 200
    And the selected task workflow is "clarify"
    And the task interpretation asks for clarification

  @api
  Scenario: TC-INTENT-004 - Infer test output and testing type from an explicit request
    Given the Quality Lifecycle Studio is available
    When I interpret the "automated-api" task prompt
    Then the response status is 200
    And the selected task workflow is "test-cases"
    And the inferred test output is "automation" and the testing type is "api"

  @api
  Scenario: TC-INTENT-005 - Preserve known test output when testing type is missing
    Given the Quality Lifecycle Studio is available
    When I interpret the "missing-testing-type" task prompt
    Then the response status is 200
    And the selected task workflow is "clarify"
    And the inferred test output is "automation" and the testing type remains unset
    And the task interpretation asks for clarification
