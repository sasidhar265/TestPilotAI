# Refactoring report

This document records the original audit batch. See the [repository layout](architecture.md#repository-layout) for current paths.

## Architecture and change scope

The original modular monolith had typed provider contracts, separate domain services and reusable
automation templates. Image builds omitted runtime instructions, shared execution coordination
depended on the application entry module, and several test fixtures relied on developer settings.
The updated application keeps the monolith and moves the shared BDD transport coordination to a
dedicated route module. The normalized OpenAPI schema comparison is recorded in validation below.

| Before                                                                   | After                                                                                           |
| ------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------- |
| `app/main.py` owned the BDD route, lifecycle bookkeeping and lock        | `app/automation_routes.py` owns the same coordination and both entry points use its shared lock |
| `app/services/` and `app/templates/` held generation and framework logic | The same homes retain generation and templates, with bounded website and image intake           |
| `automation/`, `mobile/`, `tests/`, `workspace/`, `.github/`             | Existing top-level boundaries retained, with an independent mobile CI job                       |
| `TestResults/`, `test-artifacts/`, ignored runtime output and caches     | Existing evidence retained. Local artifacts and caches are excluded from the Docker context.    |

## Implemented batches

| Batch                              | Files and changes                                                                                                                                                                                                                                                                                                | Evidence                                                                                                     |
| ---------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| Runtime boundary                   | `Dockerfile`, `.dockerignore`, `pyproject.toml`, `tests/test_packaging.py`. Copy agent policies, verify policy loading at image build, exclude local artifacts and include shipped static PDF/SVG.                                                                                                               | Policy imports and clean-context wheel assertions passed locally.                                            |
| Intake rules                       | `app/services/website_inspection.py`, `app/services/website_framework_assets.py`, `app/services/document_ingestion.py`, `app/appearance.py`, and related tests. Bound the accepted HTML stream and restrict image decoder selection to supported formats.                                                        | Mocked HTML, image, OCR and logo tests passed. Website targets must honor the uncompressed response request. |
| Execution and deterministic checks | `app/automation_routes.py`, `app/main.py`, `app/workflow_routes.py`, and affected Python tests. Share locking without a workflow-to-main import and keep developer dotenv and provider discovery outside the affected tests.                                                                                     | Auth, lifecycle, cancellation and contract checks passed.                                                    |
| Workspace and mobile automation    | `automation/Features/Ui.feature`, `automation/Services/BrowserService.cs`, `automation/StepDefinitions/WorkspaceStepDefinition.cs`, `mobile/scripts/`, `mobile/src/bootstrap.js` and mobile fixtures. Use Playwright waits, cover the current navigation and use the API sign-out endpoint from the bundled app. | Repository BDD passed its selected slice. Mobile results are listed below.                                   |
| Delivery and documentation         | `.github/workflows/ci.yml`, `mobile/package-lock.json`, README, contribution and security policies and architecture/testing documents. Validate mobile separately in CI and limit checkout credential exposure.                                                                                                  | Local syntax, dependency and build checks are listed below.                                                  |

Added `app/automation_routes.py`, `docs/architecture-audit.md`, `docs/refactoring-plan.md`,
`docs/refactoring-report.md` and `docs/testing-strategy.md`. The other 36 files changed in place. Tracked files retained their paths. The [audit](architecture-audit.md) records the original findings.

### Modified files

- **Delivery, packaging and documentation** `.dockerignore`, `.github/workflows/ci.yml`, `CONTRIBUTING.md`, `Dockerfile`, `README.md`, `SECURITY.md`, `docs/architecture.md`, `pyproject.toml`.
- **Application** `app/appearance.py`, `app/main.py`, `app/services/document_ingestion.py`, `app/services/website_framework_assets.py`, `app/services/website_inspection.py`, `app/workflow_routes.py`.
- **Repository BDD** `automation/Features/Ui.feature`, `automation/Services/BrowserService.cs`, `automation/StepDefinitions/WorkspaceStepDefinition.cs`.
- **Mobile** `mobile/package-lock.json`, `mobile/scripts/build.mjs`, `mobile/scripts/dev.mjs`, `mobile/src/bootstrap.js`, `mobile/tests/serve_backend.py`, `mobile/tests/ui/workspace.spec.js`.
- **Python tests** `tests/browser_support.py`, `tests/conftest.py`, `tests/test_api.py`, `tests/test_automation_execution_agent.py`, `tests/test_bdd_reporting.py`, `tests/test_document_ingestion.py`, `tests/test_execution_record_lifecycle.py`, `tests/test_packaging.py`, `tests/test_production_hardening.py`, `tests/test_security_performance.py`, `tests/test_user_accounts.py`, `tests/test_website_inspection.py`.
- **Tools** `tools/export_auto_finance_guide.py`.

## Validation

| Check                       | Result                                                                                                                                                                                                                                                           |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Python                      | 849 passed, 180 skipped, 85.44% branch-aware coverage with generated C# checks enabled. The original plain suite had 840 passed, 4 failed, 182 skipped.                                                                                                          |
| Opt-in Python browser suite | All 183 selected checks received outcomes across separate runs. 102 passed and 81 failed. The 68-case responsive matrix failed. An archived-commit sample reproduced its stale theme selector. The other 13 failing cases all reproduced on the archived commit. |
| Repository ReqnRoll         | 111 discovered. All 106 selected scenarios passed. Three live semantic intent scenarios and the two positive CareerPilot site scenarios were excluded because live providers and external targets were outside this review.                                      |
| Generated API ReqnRoll      | VSTest discovered `KnownResponse` and `NewAPIResponse`. Both executed and passed in the generated .NET 8 project against a disposable HTTP fixture with asserted request bodies. The separate generated C# runtime harness also passed.                          |
| Generated Selenium ReqnRoll | Generated the .NET 10 PageFactory pack from synthetic page evidence, built it with zero warnings, discovered four scenarios, and passed all four using loopback Chrome.                                                                                          |
| Build and syntax            | The .NET solution and an isolated build with SDK 8.0.408 both passed with zero warnings. Ruff, mypy and Python/JavaScript syntax checks passed. Workflow and Render YAML parsed.                                                                                 |
| Dependency checks           | NuGet advisory queries reported no findings for the repository and the two generated projects. Python `pip check` passed and advisory scan reported 42 Pillow advisories with fixes in 13.0.0.                                                                   |
| Packaging and runtime       | Clean wheel regression passed. The wheel packages application assets, while runtime policy and workspace files still require the repository or Docker layout. Docker build and Render runtime remain unverified.                                                 |
| API compatibility           | Sorted OpenAPI JSON from the original and updated code was byte-for-byte identical.                                                                                                                                                                              |
| Mobile                      | Five Node unit tests and six Playwright cases passed. Development and release bundles and Android/iOS Capacitor sync passed. Android Gradle assembly could not locate an SDK. iOS compilation requires full Xcode.                                               |
| Mobile dependencies         | The final npm advisory query reported zero findings, down from six moderate findings. The lockfile stays on Capacitor 8.                                                                                                                                         |
| Repository format gate      | Ruff passed. The repository-wide format gate still fails on existing Prettier and C# whitespace drift. Changed C# files and the new documents pass targeted checks.                                                                                              |

One intermediate repository BDD harness imported the original settings callable too early.
Domain-profile operations could therefore reach the developer-configured local store in that
intermediate run. The suite attempted its normal cleanup. Local selection revision and journal
metadata might have changed. The final harness injects the base settings before application modules
load, and all final BDD execution used temporary stores.

## Maturity change

The same five 20-point criteria from the [audit](architecture-audit.md#baseline-maturity) apply in
the same order. Score increases reflect local verification and implementation evidence. Deployment
and capacity scores remain conservative.

| Dimension             | Before | After components | After | Basis for change                                                         |
| --------------------- | -----: | ---------------- | ----: | ------------------------------------------------------------------------ |
| Repository structure  |     64 | 16/16/14/11/12   |    69 | Wheel regression and Docker context boundaries                           |
| Software architecture |     60 | 16/14/14/9/11    |    64 | Explicit shared execution coordination                                   |
| AI agent architecture |     63 | 16/16/16/9/12    |    69 | Runtime policy delivery and hermetic inventory test                      |
| Automation framework  |     64 | 16/16/16/9/14    |    71 | Actual generated API and Selenium discovery and execution                |
| Code quality          |     59 | 15/14/15/9/10    |    63 | Type gate and deterministic assertions                                   |
| Testing maturity      |     60 | 15/15/14/8/13    |    65 | Coverage and separate target-specific reports                            |
| Security              |     52 | 14/15/13/6/10    |    58 | Bounded input formats, credential minimization, residual risk documented |
| CI/CD                 |     53 | 14/15/12/8/11    |    60 | Mobile gate and checkout settings verified locally                       |
| Documentation         |     52 | 15/14/14/11/15   |    69 | Updated routes, provider policy and operating guidance                   |
| Maintainability       |     57 | 15/14/15/9/12    |    65 | Reduced executable route coupling and test setup drift                   |
| Scalability           |     35 | 9/8/6/5/8        |    36 | Deployment constraints documented                                        |
| Production readiness  |     48 | 13/14/11/6/10    |    54 | Stronger local evidence, with release gates outstanding                  |

## Remaining release work

Pillow 13 is a major dependency upgrade requiring approval. Refresh the opt-in browser assertions for the current navigation, guest appearance policy, test review controls and knowledge views. Decoder restrictions reduce exposure
to unneeded formats. They leave the applicable Pillow findings open. GitHub environment
protections, isolated generated-code execution, tenant boundaries, egress filtering, deployment
smoke, retention/restore and native signing require their own verification. SQLite execution
and script-pack contract checks ran in pytest. Native JMeter and Oracle execution still need
their respective tools and targets. The generated quotation pack still
needs its real contract, approved oracle and safe endpoint before validating financial outcomes.

## Developer entry points

Run from the repository root after setting up a local Python environment using the
[README](../README.md). Use the [testing strategy](testing-strategy.md) for the disposable BDD
target and browser prerequisites.

```bash
python -m pip install -e '.[dev]'
make lint type
python -m pytest --cov=app
dotnet build QualityLifecycleStudio.sln
npm --prefix mobile ci
npm --prefix mobile test
npm --prefix mobile run build -- --development
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

See the [refactoring plan](refactoring-plan.md) for sequencing and the
[testing strategy](testing-strategy.md) for prerequisites and commands.
