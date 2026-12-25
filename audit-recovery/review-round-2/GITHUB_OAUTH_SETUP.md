# Deprecated: GitHub OAuth App flow

Do not follow this guide. The active integration uses a GitHub App, not a GitHub OAuth App.

Use [GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md) instead. It documents the single Clouzer-owned GitHub App, per-user installation selection, read-only repository permissions, and the current callback route.

The legacy OAuth App variables (`GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITHUB_REDIRECT_URI`, and `GITHUB_TOKEN_ENCRYPTION_KEY`) are not used by the active GitHub App integration. Do not configure them for this flow.
