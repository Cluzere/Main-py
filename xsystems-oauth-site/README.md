# CLOUZER OAuth HTTPS front door (X Systems)

This small Python website preserves the existing Wispbyte-style architecture:

- The Discord bot remains the OAuth application.
- The bot validates GitHub `state`, verifies the GitHub App installation, and writes its existing JSON files locally.
- The bot continues to own Box token exchange/storage and the SQLite clipboard payloads.
- This website only forwards the existing HTTP routes through the public HTTPS hostname. It does not store OAuth credentials or state and does not need a database.

## Website files

Upload `app.py`, `requirements.txt`, and `config.json` to the **website project root** (not `public/`). Keep the X Systems Python website runtime and its managed startup command. The documented Gunicorn command is:

```sh
gunicorn --bind 0.0.0.0:$SERVER_PORT --workers 2 app:app
```

## Configure the upstream

If the website panel supports environment variables, set:

```text
CLOUZER_UPSTREAM_URL=http://195.123.189.237:25622
```

If the panel does not let you edit environment variables, create/upload `config.json` beside `app.py` with this exact content:

```json
{
  "CLOUZER_UPSTREAM_URL": "http://195.123.189.237:25622"
}
```

The app checks the environment variable first, then falls back to `config.json`. The address above is the bot IP:port supplied for this setup. It only works if the bot listener is actually bound to that allocated public port and the website node can reach it.

## Bot environment variables

Do not change these until the bot's actual listener port and network reachability are confirmed. These belong on the **bot server**, not the website:

```text
BOX_OAUTH_PORT=25622
GITHUB_APP_SETUP_URL=https://clouzer-auth.xsystemsdomains.xyz/github/callback
BOX_REDIRECT_URI=https://clouzer-auth.xsystemsdomains.xyz/callback
CLIPBOARD_PUBLIC_BASE_URL=https://clouzer-auth.xsystemsdomains.xyz
```

Keep the existing GitHub App ID, slug, and private key on the bot. Do not put them on the website. Do not remove or move the bot's JSON/SQLite files.

## Verification order

1. Start/restart the website and open `https://clouzer-auth.xsystemsdomains.xyz/`. It should return JSON with `status: online` and `upstream_configured: true`.
2. Open `https://clouzer-auth.xsystemsdomains.xyz/health`. It should return the bot listener's health response. A 502/504 means the website cannot reach the bot listener; do not change GitHub/Box callback URLs yet.
3. Only after the backend is reachable, verify the bot logs show the OAuth listener on the correct public allocation.
4. Then update GitHub App Setup URL and Box Redirect URI to the exact HTTPS URLs above, if they are not already set.
5. Test GitHub installation, Box login, and Discord clipboard copy.

## Safety

- Do not deploy this to the production bot's source or change the production startup command.
- Do not put bot credentials, GitHub private keys, Box secrets, Discord tokens, or OAuth state files on the website.
- `config.json` contains only the upstream address, not credentials. Do not add secrets to it.
- If X Systems does not expose the bot allocation to the website node, this proxy architecture cannot work with that port. Ask X Systems support for a website-to-bot ingress route or a public HTTPS reverse-proxy feature; do not guess a different port.
