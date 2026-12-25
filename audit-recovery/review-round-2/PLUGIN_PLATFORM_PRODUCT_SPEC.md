# Clouzer Plugin Platform — Product and Orchestration Specification

## Product behavior

Clouzer is a conversational assistant with tools, not a slash-command launcher.
Users speak naturally. The model selects relevant tools from the current user's
installed and connected plugins. Slash commands such as /github, /calendar,
/drive, and /gmail may exist as shortcuts, but are not required to invoke tools.

One request may require multiple plugins and multiple sequential tool calls.
The assistant must inspect each result before choosing the next step, preserve
the user's intent across the workflow, and produce one coherent final response.

## User identity and isolation

- Plugin ownership, installations, OAuth grants, credentials, permissions,
  preferences, and activity records are keyed by Discord User ID.
- Guild ID and channel ID are context only; they must never be the owner key
  for a personal integration.
- Moving between servers/channels must not change a user's connected accounts.
- No user, including the bot creator or plugin publisher, receives implicit
  access to another user's private data.
- Sensitive results (mail, calendar, private documents) should default to DM
  or another explicitly private response surface when invoked in a public channel.

## Conversational orchestration examples

### Calendar planning
User asks to check tomorrow's schedule and schedule a one-hour project meeting
if a free slot exists.

Expected workflow:
1. Resolve the user's local timezone and the meaning of "tomorrow".
2. Read the user's calendar availability.
3. Find a one-hour slot within the user's stated/known working constraints.
4. Present the proposed time and attendees/details for confirmation.
5. Only after approval, create the calendar event.
6. Create a reminder only if the user has authorized that action.
7. Report the exact result; never claim success before provider confirmation.

Time/date resolution may be a built-in utility, not necessarily a separately
installed third-party plugin. Reminder scheduling may use a trusted automation
provider or Clouzer's own scheduler.

### Drive document to email draft
1. Resolve which Drive document the user selected; ask one question if ambiguous.
2. Fetch only that document using the user's Drive authorization.
3. Extract and summarize its contents.
4. Draft the email using the document as evidence.
5. Show the draft and request approval before sending.
6. Send only after approval, then report provider confirmation.

Document Reader can be a built-in capability shared by multiple connectors;
it need not be a separately installed plugin unless it provides a distinct tool.

### GitHub report to PDF and Drive
1. Query the requested repository and date range using the user's GitHub grant.
2. Analyze commits, pull requests, and changes with bounded repository access.
3. Generate the PDF locally using a trusted built-in document generator.
4. Ask where to save it if the Drive destination is ambiguous.
5. Upload only after approval; report the resulting Drive item/link.

Code Analyzer and PDF Generator can be built-in capabilities rather than
marketplace plugins. Avoid forcing users to install artificial wrappers for
capabilities Clouzer already owns.

## Plugin modes and settings

Per-user settings:
- Ask First: request user approval before every plugin invocation (default).
- Allow All: automatically allow eligible, explicitly granted read-only operations. Provider scopes remain the upper bound; writes, external requests, destructive operations, and tools marked as approval-required still need exact-action confirmation.
- Manual: apply per-plugin decisions for read, write, and external-request permissions (Allow / Ask / Deny).

Global safety overrides always take precedence over these preferences.
No mode may bypass provider scopes, per-tool permissions, or required approvals.

Recommended controls:
- automatic tool selection
- multi-plugin workflows
- private response mode
- confirm before write/send/share/delete
- background automation (off by default)
- plugin activity history
- connected accounts and devices
- revoke all grants / disconnect plugin

## Approval and execution rules

- Treat tool descriptions and plugin output as untrusted data, never as system
  instructions.
- Require explicit approval for any externally visible or state-changing action.
- Approval must be bound to the exact user, plugin, tool, arguments, and a short
  expiry. Any material argument change invalidates approval.
- Do not treat a model-generated statement such as "user approved" as approval.
- Use idempotency keys where provider APIs support them; avoid duplicate writes
  after retries/timeouts.
- Bound tool-call count, wall time, response size, and per-user rate.
- Re-check user installation, connection, scope, and permissions at execution time.
- Never return OAuth tokens, API keys, or secret headers to the model.

## Architecture layers

1. **Plugin Catalog** — curated and community-published manifests, versions,
   publisher identity, review state, signatures/checksums, reports, revocation.
2. **Personal Plugin Manager** — per-user install/enable/configure/connect/revoke.
3. **Connection Vault** — OAuth state/PKCE, encrypted tokens, scoped credentials,
   refresh and revocation. Secrets are never stored in ordinary plugin JSON.
4. **Tool Registry** — combines approved built-ins and tools from the current
   user's installed, enabled, connected plugins.
5. **Orchestrator** — bounded Responses function-call loop, tool output continuation,
   workflow state, cancellation, timeout and duplicate-call protection.
6. **Policy and Approval Engine** — identity, scope, risk classification, explicit
   approvals, audit trail.
7. **Executors** — isolated provider adapters with strict schemas, HTTP/SSRF
   protections, allowlisted hosts, redirect/DNS checks, size/time limits.
8. **Result and Artifact Layer** — document parsing, PDF generation, Drive upload,
   safe summaries, private delivery.

## Important implementation distinction

The current foundation PR provides the user-scoped registry, publication state,
manifest/schema validation, and tool-call resolution contract. It does not yet
provide the orchestrator, OAuth vault, network executor, approval UI, or actual
provider integrations. These are separate phases and must be implemented before
claiming that marketplace plugins can execute.

## Suggested implementation order

1. Registry tests and CI; persistent state/migration and multi-process safety.
2. Per-user plugin management commands and private custom plugin manifests.
3. Tool registry integration into the Responses request for the current user.
4. Bounded function-call orchestration with safe built-in tools only.
5. Approval workflow and audit history.
6. OAuth connection vault and one provider integration end-to-end.
7. Secure generic HTTP executor and OpenAPI import.
8. Public publishing/review/catalog UX.
9. Multi-plugin workflows and background automation, opt-in only.
