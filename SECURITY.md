# Security policy

Report suspected vulnerabilities privately to the repository's organization security contact.
Do not open a public issue containing credentials, prompts, customer requirements, Jira data, or
exploit details.

## Security requirements

- Never commit `.env`, GitHub credentials, Jira tokens, or generated customer data.
- Use synthetic test data only.
- Keep Copilot tools and workspace mutation disabled during generation.
- Treat model output as untrusted and validate it before rendering or export.
- Keep Jira publishing explicit and least privileged.
- Rotate a credential immediately if it appears in source, logs, chat, or CI output.
- Treat `.agent-memory/test_suites.db` as organizational data. Keep it out of Git and apply the
  deployment environment's access, backup, and deletion controls. Enabled memory requires an
  externally managed Fernet key; the complete SQLite snapshot is encrypted on disk. Plaintext
  legacy databases are refused. Retention defaults to 30 days, with expiry on access, startup,
  and hourly during operation. See `docs/memory-protection.md` for migration and erasure.
- Guest sessions may access the static Quality workspace preview and basic profile/language
  metadata only. Progress, execution history, reports, business rules and knowledge require
  authenticated access. Keep guest entry disabled when a preview is not required.

## Production boundary

Use a TLS-terminating access boundary with explicit `ALLOWED_HOSTS`. The service bearer token
grants broad workspace access. When an approved identity-aware proxy injects it, restrict direct
access to the upstream and account for the workspace role checks that otherwise rely on a signed
browser session. The checked-in Render service alone provides no evidence of that proxy topology.
Treat the deployment as one trusted workspace pending tenant-isolation verification.

The application rejects oversized and overly expansive document archives, but this is not malware
scanning. Production ingress must quarantine uploads and pass them through the organization's
malware/content-disarm service before forwarding them. Rotate the upstream bearer token and all
provider credentials through the approved secret manager.

## Reviewed automation execution

Review the complete pack, including project files, build configuration, dependencies and scripts.
Build and test code share the runner trust boundary. Keep credentials scoped to a disposable target
and restrict runner egress, filesystem access and repository permissions. Use protected execution
environments and retain only required, redacted evidence. Approval records and manifest digests
provide workflow evidence and integrity checks. Runner isolation and approved-source provenance
remain deployment responsibilities.

Website intake uses DNS validation, pinned connections, redirect revalidation and an identity HTML
response budget. Enforce network-level egress restrictions as defense in depth. Treat documents,
website observations and provider outputs as untrusted through approval and rendering.
