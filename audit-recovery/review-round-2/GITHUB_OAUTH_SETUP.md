# GitHub connection for Clouzer

This branch adds a per-Discord-user GitHub OAuth connection to `/plugin`.
It does not deploy itself and does not change the Wispbyte startup command.

## GitHub OAuth App

Create a GitHub OAuth App in GitHub Developer Settings.

- Homepage URL: the public HTTPS URL of the Clouzer OAuth listener.
- Authorization callback URL: the exact public HTTPS URL ending in `/github/callback`.
- Keep the Client Secret private; put it only in Wispbyte environment variables.

The listener uses the existing OAuth callback service and the configured `PORT`
(or `BOX_OAUTH_PORT`, default 15497). The public HTTPS route must proxy
`/github/callback` to that listener.

## Wispbyte environment

Set these values in the bot's environment:

- `GITHUB_CLIENT_ID`: OAuth App Client ID.
- `GITHUB_CLIENT_SECRET`: OAuth App Client Secret.
- `GITHUB_REDIRECT_URI`: exact public callback URL, for example
  `https://YOUR_PUBLIC_HOST/github/callback`.
- `GITHUB_TOKEN_ENCRYPTION_KEY`: a Fernet key generated once with
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
- Optional `GITHUB_TOKEN_FILE`: defaults to `github_tokens.enc.json`.

Install the Python dependency `cryptography` in the Wispbyte runtime before
starting this branch. Do not paste the generated key or Client Secret into chat,
GitHub commits, or ordinary JSON files.

## Permission scope

The initial OAuth App asks for `read:user public_repo`. This supports public
repository access only. It does not request broad private-repository access.
For private repositories, use a GitHub App with narrowly selected repository
permissions and repository selection rather than expanding this OAuth App to
the broad `repo` scope.

## User flow

1. A user opens `/plugin` and selects GitHub.
2. Connect creates a one-time, 10-minute OAuth state bound to that Discord user ID.
3. GitHub redirects to `/github/callback`; the callback exchanges the code and
   verifies the GitHub account identity.
4. The access token is encrypted with Fernet and stored under that Discord user ID.
5. The panel derives Connected status from the encrypted credential store.
6. Disconnect revokes the OAuth grant with GitHub before deleting the local token.

The token store is separate from `plugin_settings.json`; no token is sent to the
model or exposed in Discord messages. OAuth state is in-memory and expires on
process restart, so a user simply starts Connect again if the process restarts.

## Not yet included

This provides authentication and connection management only. It does not yet
wire GitHub repository tools into the Responses API or implement repo actions.
Those require a separate least-privilege tool executor and per-action approval
policy. The current OAuth scope is read/write-capable for public repositories
at the provider level, so Clouzer must still expose only read-only operations
until a narrower GitHub App permission model is implemented.
