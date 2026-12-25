# Clouzer GitHub App setup

This is the active GitHub integration. It uses one Clouzer-owned GitHub App; users do not create OAuth Apps, paste personal access tokens, or handle API keys.

## GitHub App registration

- **App name:** Clouzer Ai
- **Homepage URL:** https://github.com/Cluzere/Main-py
- **Setup URL:** https://clouzer-box.wispbyte.app/github/callback
- **Webhook:** inactive; no webhook events are required for repository operations.
- **User authorization during installation:** not required.
- **Repository permissions:**
  - Metadata: Read-only (required)
  - Contents: Read & write (required for branch and file commits)
- **Subscribe to events:** none.
- **Installation scope:** Any account, so each Discord user can install it on their own account or organization and select only the repositories Clouzer may access.

The Setup URL above is the public HTTPS route. The Wispbyte listener continues to use port 15497 behind the existing HTTPS host mapping; do not append :15497 to the public callback URL.

**Important for existing installations:** enable **Redirect on update** in the GitHub App settings under **Post installation**. GitHub only redirects after an installation update when this option is enabled. When a user connects an App that is already installed, the installation page must complete an update (for example, save the repository selection) so GitHub invokes the Setup URL and returns the one-time `state`. Without this setting, the Discord-to-GitHub account mapping cannot be created by this setup-URL flow.

## Wispbyte environment

Add `cryptography` to the host's `/home/container/requirements.txt` before enabling Connect. Set the following values in Wispbyte Environment (never in Git):

- `GITHUB_APP_ID`: numeric App ID (not Client ID).
- `GITHUB_APP_SLUG`: exact slug from the GitHub App page URL.
- `GITHUB_APP_SETUP_URL`: `https://clouzer-box.wispbyte.app/github/callback`.
- `GITHUB_APP_PRIVATE_KEY_BASE64`: base64-encoded contents of the downloaded PEM private key. This avoids newline handling issues. Keep it secret.
- `GITHUB_APP_INSTALLATIONS_FILE`: `/home/container/github_app_installations.json` so mappings survive process restarts and do not depend on the working directory.
- `GITHUB_APP_PENDING_FILE` (optional): `/home/container/github_app_pending.json`. If omitted, the pending-state file is created beside the installations file. This persists the one-time Discord-to-GitHub callback state across a bot restart during the installation flow.

Alternatively, use `GITHUB_APP_PRIVATE_KEY` with the PEM contents and preserved newlines instead of the base64 variable. Set only one private-key variable.

Never commit the private key or paste it into Discord/chat. Installation access tokens are minted on demand, cached in memory briefly, and never written to disk. The local JSON file stores only Discord-user-to-installation mappings.

## User flow and safety boundary

1. A user opens `/plugin` and selects GitHub.
2. Connect creates a random one-time state bound to that Discord user for up to 10 minutes.
3. GitHub asks the user to choose an account/organization and repositories.
4. GitHub redirects to the Setup URL. The callback consumes the state, verifies the installation with the App credentials, and binds it to the initiating Discord user.
5. The plugin panel derives Connected status from the installation mapping, not a manually editable UI flag.
6. Disconnect removes only that Discord user's local mapping and cached token. To revoke the GitHub-side installation too, uninstall Clouzer from GitHub Settings → Applications → Installed GitHub Apps.

Available model tools:
- Read: list installed repositories, read repository metadata, list branches, and read text files (256 KB maximum; 20,000 characters returned to the model).
- Write: create a working branch, create a new file on that branch, and update an existing file on that branch using its latest blob SHA.
- Not exposed: direct default-branch commits, branch deletion, issue/PR writes, workflow dispatch, repository settings, or admin actions.

Every write operation requires one-time DM approval bound to the Discord user and exact tool arguments. Allow All never bypasses write confirmation. The model should create a working branch before file changes; it must read an existing file again to obtain its current blob SHA before updating. Installation tokens are scoped to Contents read for read operations and Contents write only for approved write operations.

## Operational checks

Before asking users to Connect, confirm all four required GitHub App settings are present, `cryptography` imports in the running Python environment, the callback route is reachable over HTTPS, and the installation mapping path is writable. The OAuth listener is started by the existing bot process; code and environment changes do not take effect in an already-running process until a controlled restart.

Do not change the existing Wispbyte startup command as part of this setup.
