# CLOUZER OAuth HTTPS front door (X Systems)

This small Python website preserves the existing Wispbyte-style architecture:

- The Discord bot remains the OAuth application.
- The bot validates GitHub `state`, verifies the GitHub App installation, and writes its existing JSON files locally.
- The bot continues to own Box token exchange/storage and the SQLite clipboard payloads.
- This website only forwards the existing HTTP routes through the public HTTPS hostname. It does not store OAuth credentials or state and does not need a database.

## Website files

Upload `app.py` and `requirements.txt` to the **website project root** (not `public/`). Keep the X Systems Python website runtime and its managed startup command. The documented Gunicorn command is:

```sh
gunicorn --bind 0.0.0.0:$SERVER_PORT --workers 2 app:app
```

## Website environment variable

Set this in the website's own environment settings:

```text
CLOUZER_UPSTREAM_URL=http://195.123.189.237:25622
```

That address is based on the bot IP:port supplied for this setup. It only works if the bot listener is actually bound to the allocated public port and that port accepts inbound TCP from the website node.

## Bot environment variables

After confirming that port `25622` is the bot's assigned reachable allocation, set these on the **bot server**, not on the website:

```text
BOX_OAUTH_PORT=25622
GITHUB_APP_SETUP_URL=https://clouzer-auth.xsystemsdomains.xyz/github/callback
BOX_REDIRECT_URI=https://clouzer-auth.xsystemsdomains.xyz/callback
CLIPBOARD_PUBLIC_BASE_URL=https://clouzer-auth.xsystemsdomains.xyz
```

Keep the existing GitHub App ID, slug, and private key on the bot. Do not put them on the website. Do not remove or move the bot's JSON/SQLite files.

## Verification order

1. Start the website and open `https://clouzer-auth.xsystemsdomains.xyz/`. It should return JSON with `status: online`.
2. Open `https://clouzer-auth.xsystemsdomains.xyz/health`. It should return the bot listener's `clouzer-box-oauth` health response. A 502/504 means the website cannot reach the bot listener; do not change GitHub/Box callback URLs yet.
3. Only after /health succeeds, verify the bot logs show the OAuth listener on `0.0.0.0:25622`.
4. Then update GitHub App Setup URL and Box Redirect URI to the exact HTTPS URLs above, if they are not already set.
5. Test GitHub installation, Box login, and Discord clipboard copy.

## Safety

- Do not deploy this to the production bot's source or change the production startup command.
- Do not put bot credentials, GitHub private keys, Box secrets, Discord tokens, or OAuth state files on the website.
- If X Systems does not expose the bot allocation to the website node, this proxy architecture cannot work with that port. In that case, ask X Systems support for a website-to-bot ingress route or a public HTTPS reverse-proxy feature; do not guess a different port.
