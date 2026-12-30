# Clouzer GitHub App setup

Use one Clouzer-owned GitHub App with per-user installations. The Fine-grained PAT alternative is documented in [GITHUB_PAT_SETUP.md](./GITHUB_PAT_SETUP.md).

## GitHub App registration
- **App name:** Clouzer Ai
- **Homepage URL:** https://github.com/Cluzere/Main-py
- **Setup URL:** Stable public tunnel callback: `https://<your-tunnel-host>/github/callback`. Supported options are an ngrok reserved domain (`NGROK_DOMAIN`) or a named Cloudflare Tunnel. Cloudflare Quick Tunnel URLs are temporary and must not be used here.
- **Webhook:** inactive; no webhook events are required.
- **User authorization during installation:** not required.
- **Permissions:** Metadata read; Contents read/write; Actions read/write; Workflows read/write; Issues read/write; Pull requests read/write; Checks read; Commit statuses read; Administration read.
- **Subscribe to events:** none.
- **Installation scope:** Any account.

The Setup URL forwards to the bot's `/github/callback` handler. The local listener port must not appear in the public URL. Enable **Redirect on update** under GitHub App → Post installation.

## Bot environment
Add `cryptography` and `pyngrok` to the bot service runtime requirements before enabling Connect. Set environment variables in the bot service, never in Git:
- `GITHUB_APP_ID`: numeric App ID.
- `GITHUB_APP_SLUG`: exact App slug.
- `NGROK_AUTHTOKEN`: secret ngrok account token.
- `NGROK_DOMAIN`: reserved static hostname only, without scheme.
- Alternative named Cloudflare: `CLOUDFLARE_TUNNEL_TOKEN` and `CLOUZER_PUBLIC_OAUTH_URL`.

The bot derives `GITHUB_APP_SETUP_URL` as the selected stable tunnel URL plus `/github/callback` after public `/health` verification. ngrok takes priority when both ngrok variables are present; otherwise a named Cloudflare Tunnel is used when configured. Quick Tunnel is diagnostic-only.

Keep `GITHUB_APP_PRIVATE_KEY_BASE64` secret. Persist `GITHUB_APP_INSTALLATIONS_FILE` and optional `GITHUB_APP_PENDING_FILE` outside the repository. Never commit private keys or share them in chat.

## User flow
1. Open `/plugin` and select GitHub.
2. Connect creates a one-time state bound to the Discord user.
3. GitHub lets the user choose an account and repositories.
4. GitHub redirects to the Setup URL; the callback consumes the state and binds the installation.
5. Connected status comes from the installation mapping.
6. Disconnect removes that user's local mapping.

Every mutation requires one-time DM approval. File edits must target a working branch and use the latest blob SHA.

## Operational checks
Verify the GitHub App settings, `cryptography` and `pyngrok` imports, public callback reachability, and writable persistence paths. Tunnel and listener start inside the bot process. Changes require a controlled restart; production must not be restarted without explicit authorization.
