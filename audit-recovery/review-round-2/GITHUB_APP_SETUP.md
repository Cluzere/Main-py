# Clouzer GitHub App setup

This is the recommended GitHub integration. It uses one Clouzer-owned GitHub App with per-user installations. A separate Fine-grained PAT alternative is documented in [GITHUB_PAT_SETUP.md](./GITHUB_PAT_SETUP.md); PAT mode is limited to standard repository tools.

## GitHub App registration

- **App name:** Clouzer Ai
- **Homepage URL:** https://github.com/Cluzere/Main-py
- **Setup URL:** Set this in GitHub App settings to the stable public tunnel callback `https://<your-tunnel-host>/github/callback`. Supported stable options are an ngrok reserved domain (`NGROK_DOMAIN`) or a named Cloudflare Tunnel. Cloudflare Quick Tunnel (`trycloudflare.com`) is temporary and must not be used for the GitHub App Setup URL.
- **Webhook:** inactive; no webhook events are required for repository operations.
- **User authorization during installation:** not required.
- **Repository permissions required by the expanded GitHub workspace:**
  - Metadata: Read-only
  - Contents: Read & write
  - Actions: Read & write (workflow dispatch, run inspection, cancellation/reruns, artifacts)
  - Workflows: Read & write (create/update workflow YAML under .github/workflows)
  - Issues: Read & write
  - Pull requests: Read & write
  - Checks: Read-only
  - Commit statuses: Read-only
  - Administration: Read-only (collaborator access inspection)
- **Subscribe to events:** none.
- **Installation scope:** Any account, so each Discord user can install it on their own account or organization and select only the repositories Clouzer may access.

The Setup URL is a public HTTPS route to the bot's `/github/callback` handler, forwarded by ngrok or Cloudflare Tunnel to the bot's local HTTP listener. The listener port must never appear in the public URL. The selected stable tunnel hostname must remain unchanged and the GitHub App Setup URL must match it exactly.

**Important for existing installations:** enable **Redirect on update** in the GitHub App settings under **Post installation**. GitHub only redirects after an installation update when this option is enabled. When a user connects an App that is already installed, the installation page must complete an update (for example, save the repository selection) so GitHub invokes the Setup URL and returns the one-time `state`. Without this setting, the Discord-to-GitHub account mapping cannot be created by this setup-URL flow.

## CLOUZER bot environment

Add `cryptography` and `pyngrok` to the host's `/home/container/requirements.txt` before enabling Connect. `pyngrok` is required only when using the ngrok provider. Set the following values in the **bot service** environment (never in Git):

- `GITHUB_APP_ID`: numeric App ID (not Client ID).
- `GITHUB_APP_SLUG`: exact slug from the GitHub App page URL.
- `NGROK_AUTHTOKEN`: ngrok account authentication token (secret).
- `NGROK_DOMAIN`: the reserved static hostname assigned to your ngrok account (hostname only, no `https://`).
- **Alternative Cloudflare named tunnel:** `CLOUDFLARE_TUNNEL_TOKEN` and `CLOUZER_PUBLIC_OAUTH_URL`.

The bot derives `GITHUB_APP_SETUP_URL` at startup as the selected stable tunnel URL plus `/github/callback`, only after the public `/health` endpoint is verified. ngrok takes priority when both `NGROK_AUTHTOKEN` and `NGROK_DOMAIN` are configured; otherwise the bot uses a named Cloudflare Tunnel when configured, or a diagnostic-only Quick Tunnel.
- `GITHUB_APP_PRIVATE_KEY_BASE64`: base64-encoded contents of the downloaded PEM private key. This avoids newline handling issues. Keep it secret.
- `GITHUB_APP_INSTALLATIONS_FILE`: `/home/container/github_app_installations.json` so mappings survive process restarts and do not depend on the working directory.
- `GITHUB_APP_PENDING_FILE` (optional): `/home/container/github_app_pending.json`. If omitted, the pending-state file is created beside the installations file. This persists the one-time Discord-to-GitHub callback state across a bot restart during the installation flow.

Alternatively, use `GITHUB_APP_PRIVATE_KEY` with the PEM contents and preserved newlines instead of the base64 variable. Set only one private-key variable.

Never commit the private key or paste it into Discord/chat. Installation access tokens are minted on demand, cached in memory briefly, and never written to disk. The local JSON file stores only Discord-user-to-installation mappings.

For the alternative encrypted Fine-grained PAT connection, configure `GITHUB_PAT_ENCRYPTION_KEY` and `GITHUB_PAT_STORE_FILE` as described in [GITHUB_PAT_SETUP.md](./GITHUB_PAT_SETUP.md). The PAT key must remain stable across restarts. PAT login does not use this callback.

## User flow and safety boundary

1. A user opens `/plugin` and selects GitHub.
2. Connect creates a random one-time state bound to that Discord user for up to 10 minutes.
3. GitHub asks the user to choose an account/organization and repositories.
4. GitHub redirects to the Setup URL. The callback consumes the state, verifies the installation with the App credentials, and binds it to the initiating Discord user.
5. The plugin panel derives Connected status from the installation mapping, not a manually editable UI flag.
6. Disconnect removes only that Discord user's local mapping and cached token. To revoke the GitHub-side installation too, uninstall Clouzer from GitHub Settings → Applications → Installed GitHub Apps.

Available model tools (59 total at this release):
- Repository/code: installed repository listing, repository metadata, recursive Git tree, directory browsing, file read/create/update/delete, code search, branch/commit/issue/PR search, branches, commits, compare, tags, and releases.
- GitHub Actions/CI: workflow discovery, workflow dispatch, run listing/details, bounded wait/polling, job listing, job logs, reruns, artifact listing, and temporary artifact download URLs. This supports APK builds when the target repository already has a compatible Android workflow (or Clouzer creates one with Workflows: write).
- Pull requests/reviews: list/read PRs and changed files, create/update/merge PRs, inspect reviews/comments, submit reviews, and request reviewers.
- Issues: search/list/read/create/update/comment, labels, and collaborator access inspection.
- Checks: check runs, combined commit status, and API rate-limit inspection.
- Not exposed: secrets, arbitrary API URLs, organization administration, changing repository security settings, or direct writes to the default branch through file operations.

Every mutation requires one-time DM approval bound to the Discord user and exact tool arguments. Allow All never bypasses write confirmation. File edits must target a working branch and use the latest blob SHA. Installation tokens are minted per operation using the narrow permission profile required by that tool; workflow-file changes additionally require Workflows: write.

## Operational checks

Before asking users to Connect, confirm all four required GitHub App settings are present, `cryptography` imports in the running Python environment, the callback route is reachable over HTTPS, and the installation mapping path is writable. The OAuth listener and `cloudflared` are started by the existing bot process; code and environment changes do not take effect in an already-running process until a controlled restart. Do not restart production without explicit authorization.

Do not change the existing X Systems startup command as part of this setup.
