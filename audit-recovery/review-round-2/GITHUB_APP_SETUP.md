# Clouzer GitHub App setup

This integration uses a single GitHub App owned by the Clouzer maintainer. End users do not create OAuth Apps, paste tokens, or handle API keys.

## GitHub App registration (one-time)

Create a GitHub App in the maintainer's GitHub account or organization:

- **GitHub App name:** Clouzer (or another available name)
- **Homepage URL:** Clouzer's public bot/project page
- **Setup URL:** `https://YOUR_PUBLIC_HOST/github/callback`
- **Webhook:** not required for the initial read-only integration; leave inactive.
- **User authorization during installation:** not required for the initial read-only repository tools.
- **Repository permissions:**
  - Metadata: Read-only (required by GitHub)
  - Contents: Read-only
- **Subscribe to events:** none required for the initial read-only integration.
- **Where can this GitHub App be installed?:** Any account, if the maintainer intends to let users connect personal or organization repositories.

The user clicks Connect in `/plugin`, selects a GitHub account or organization, selects the repositories, and installs the app. GitHub redirects to the Setup URL with a one-time state and installation ID. Clouzer binds that installation to the Discord user who initiated Connect.

## Wispbyte environment

Add `cryptography` to the host's `/home/container/requirements.txt` before enabling GitHub App Connect. The signing code uses this library to create short-lived App JWTs. Then set these variables in the hosting environment only after the App is registered:

- `GITHUB_APP_ID`: numeric App ID (not the Client ID).
- `GITHUB_APP_SLUG`: URL slug shown on the GitHub App page.
- `GITHUB_APP_SETUP_URL`: exact HTTPS Setup URL ending in `/github/callback`.
- `GITHUB_APP_PRIVATE_KEY`: PEM private key content, preserving newlines (or use the base64 alternative).
- `GITHUB_APP_PRIVATE_KEY_BASE64`: optional base64-encoded PEM; use this instead of the multiline variable if the host handles newlines poorly.
- `GITHUB_APP_INSTALLATIONS_FILE`: optional path for the local installation mapping JSON.

Never put the private key in the repository, Discord messages, plugin manifests, or model prompts. Installation access tokens are minted on demand, cached in memory briefly, and never written to disk. The installation database contains Discord-user-to-installation mappings, not access tokens.

## Initial capability boundary

The initial GitHub tools are read-only:
- list repositories available to the installation;
- read repository metadata;
- list branches;
- read text files up to 256 KB.

The App requests only Contents: Read and Metadata: Read. Write, issue creation, pull request creation, workflow dispatch, and administrative actions are intentionally not exposed. They require a separate explicit permission design and action-specific confirmation before implementation.

## Disconnect and revocation

Disconnect removes the local Discord-user-to-installation association and cached token. The user should also uninstall Clouzer from GitHub Settings → Applications → Installed GitHub Apps to revoke the installation at GitHub itself. A future webhook handler can detect provider-side uninstallation and clear stale mappings automatically.
