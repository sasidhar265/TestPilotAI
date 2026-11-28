# Refactoring plan

Keep the FastAPI monolith and the current public surfaces. Make each change reversible through a
source revert and rerun the relevant contract tests before rollout.

| Order | Scope                                                                                | Complexity | Exit evidence                                                 |
| ----- | ------------------------------------------------------------------------------------ | ---------- | ------------------------------------------------------------- |
| 1     | Deliver runtime agent policy, limit website response decoding, complete wheel assets | Small      | Runtime policy loader and clean wheel test pass               |
| 2     | Isolate auth fixtures and remove the workflow-to-main execution import               | Small      | Auth, execution history, overlap and cancellation checks pass |
| 3     | Add lockfile-backed mobile checks alongside existing CI                              | Small      | Node tests and development bundle pass                        |
| 4     | Verify full package discovery and execution separately from host automation          | Medium     | Named TRX scenarios against declared disposable fixtures      |
| 5     | Verify protected environments, egress, independent runner identities and provenance  | Large      | Approved infrastructure design and recovery exercise          |
| 6     | Assess dependency locking, storage placement and replica coordination                | Large      | Reproducibility, isolation and load evidence                  |

The source tree keeps its existing top-level directories. The new execution coordination module is
placed alongside the existing route modules. Further extraction should follow business capabilities
and have contract snapshots before moving handlers. Preserve the mandatory provider assignments,
approved quotation JSON, and the shared framework layout throughout.

Separate decisions are required for executing generated code in a new trust boundary, tenant
partitioning, database migrations, dependency upgrades needing native changes, and changing
deployment topology. No rollout is part of this audit. See the
[audit backlog](architecture-audit.md#findings-and-priorities).
