# CLOUZER X Systems OAuth Website

This folder is deployed as the standalone HTTPS website `clouzer-auth.xsystemsdomains.xyz`.
The website receives Box/GitHub browser callbacks and stores short-lived callback events in SQLite.
The bot initiates outbound HTTPS polling; this website never connects to the bot container.

## Website environment variables

- `OAUTH_SHARED_SECRET`: same random secret as the bot, at least 32 characters.
- `OAUTH_DB_PATH`: persistent writable path, for example `/home/container/data/oauth_queue.sqlite3`.
- `BOX_CLIENT_ID`: Box application client ID (public identifier; never put the client secret here).
- `BOX_REDIRECT_URI`: `https://clouzer-auth.xsystemsdomains.xyz/callback`.

## Bot environment variables

- `OAUTH_PUBLIC_URL`: `https://clouzer-auth.xsystemsdomains.xyz`.
- `OAUTH_SHARED_SECRET`: exactly the same value as the website.
- `BOX_REDIRECT_URI`: `https://clouzer-auth.xsystemsdomains.xyz/callback`.
- `GITHUB_APP_SETUP_URL`: `https://clouzer-auth.xsystemsdomains.xyz/github/callback`.
- Keep `BOX_CLIENT_ID`, `BOX_CLIENT_SECRET`, GitHub App ID/slug/private key, and token/store paths on the bot only.

## X Systems website startup

Deploy `app.py` and this `requirements.txt` in the Python web app. Use the existing Gunicorn entrypoint `app:app` and bind to the port assigned by X Systems. Ensure the parent directory of `OAUTH_DB_PATH` is persistent across restarts and writable by the app user.

## Provider settings

Set the Box application's redirect URI to the exact Box redirect URI above. Set the GitHub App's Setup URL to the GitHub callback URL above. Do not change the GitHub App ID, private key, or permissions.

## Important

Do not expose `OAUTH_SHARED_SECRET` in URLs, logs, source files, or Discord. Do not delete existing Box token or GitHub installation files during migration. The old bot listener can remain enabled until both provider flows are tested.