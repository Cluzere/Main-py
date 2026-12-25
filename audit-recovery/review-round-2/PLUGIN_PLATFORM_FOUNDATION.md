# Clouzer Plugin Platform — Foundation

## Status
This is the first foundation layer, not a finished marketplace or executor.

## Identity and isolation
- Plugin ownership is tied to the publishing Discord user ID.
- Installations are keyed by the installing Discord user ID, not guild ID.
- A public plugin can be installed only after an explicit review approval.
- A private/custom plugin is available only to its owner.
- Plugin function names are namespaced to prevent collisions.

## Manifest
A plugin manifest contains:
- `id`, `name`, `description`, `version` (SemVer)
- `permissions`: `read`, `write`, `external_request`
- `tools[]`: name, description, JSON Schema parameters, and `requires_approval`

Supported schema types: object, string, integer, number, boolean, array, null.
Unknown object keys are rejected. Schema nesting, property counts, array sizes,
manifest bytes, plugin counts, and tool counts are bounded.

## Safety boundary
This layer intentionally does not run uploaded Python/JavaScript, shell commands,
or arbitrary URLs. It also does not store API keys or OAuth tokens. Those require
a separately reviewed executor, SSRF-safe network policy, encrypted secret store,
OAuth state/PKCE handling, rate limits, audit logs, and approval enforcement.

## Integration contract
- Call `PluginPlatform.tools_for_user(discord_user_id)` when constructing Responses tools.
- For each returned function call, call `resolve_tool_call(discord_user_id, name, arguments)`.
- Do not execute the result directly yet. Route it through the future policy/approval/executor layer.
- Never substitute a guild ID for the Discord user ID.
