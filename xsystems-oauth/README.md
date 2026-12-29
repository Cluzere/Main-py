# CLOUZER X Systems OAuth Website

This folder is deployed as the standalone HTTPS website `clouzer-auth.xsystemsdomains.xyz`.
The website receives Box/GitHub browser callbacks and stores short-lived callback events in SQLite.
The bot initiates outbound HTTPS polling; this website never connects to the bot container.

## Website private configuration

If X Systems does not pass custom startup variables into the Python process, create a private file named `oauth.env` directly in `/home/container/`, beside `app.py` (not in `public/` and not in GitHub). The app reads this file at startup without executing it as shell code. Existing process environment variables take precedence.

Contents:

```dotenv
OAUTH_SHARED_SECRET=replace_with_a_new_random_secret_at_least_32_characters
OAUTH_DB_PATH=/home/container/data/oauth_queue.sqlite3
BOX_CLIENT_ID=your_box_client_id
BOX_REDIRECT_URI=https://clouzer-auth.xsystemsdomains.xyz/callback
```

Use a newly generated secret and set the exact same value in the bot environment. Do not paste the secret into GitHub, logs, Discord, or chat. Restart the X Systems website after creating or changing this file. Keep the file outside any public/static directory.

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