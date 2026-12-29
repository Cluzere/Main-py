# CLOUZER GitHub authentication — GitHub App and PAT

## Supported connection methods

CLOUZER supports two per-Discord-user GitHub authentication methods:

1. **GitHub App (recommended/default).** The user installs the Clouzer-owned App and selects the repositories it may access. Installation tokens are minted on demand and scoped to the requested permissions. The existing App integration and expanded tool set remain intact.
2. **Fine-grained Personal Access Token (PAT) (alternative).** The user submits their own PAT through the private Discord `/plugin` modal. CLOUZER verifies it against `GET /user`, encrypts it at rest, and binds it to that Discord user ID. PAT mode exposes standard repository tools only; App-installation discovery tools are intentionally hidden because a PAT is not an App installation token.

Only one method should be active for a Discord user at a time. Disconnect the current method before switching. Disconnect removes the local per-user credential; it does not revoke a GitHub App installation or revoke a PAT at GitHub.

## Fine-grained PAT creation

Create a Fine-grained PAT in GitHub Settings → Developer settings → Personal access tokens → Fine-grained tokens.

Recommended settings:
- **Resource owner:** the GitHub account or organization that owns the repositories.
- **Repository access:** only the specific repositories CLOUZER should access.
- **Repository permissions:**
  - Metadata: Read-only (required).
  - Contents: Read-only for inspection; Read and write only if you intend to let CLOUZER create branches and edit files.
  - Workflows: Read and write only if you intend to edit files under `.github/workflows/`.
- **Expiration:** choose a bounded expiration and rotate the PAT before it expires.

Do not grant organization-wide access or unrelated permissions. GitHub enforces the token's repository and permission limits even if a CLOUZER operation is requested.

## X Systems environment

The GitHub App already requires `cryptography`; the PAT feature uses the same dependency. Add these environment variables to the **bot** service on X Systems:

- `GITHUB_PAT_ENCRYPTION_KEY`: a Fernet key used to encrypt the PAT store. Generate a new key with:
  ```bash
  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```
  Store the output as a secret in X Systems. Do not put the key in Git, Discord, or ChatGPT.
- `GITHUB_PAT_STORE_FILE`: an absolute path on persistent storage, for example `/home/container/github_pat_connections.enc`.

Keep the existing GitHub App environment and callback settings unchanged. PAT login does not use the OAuth callback or broker. The encryption key must remain stable across restarts; losing or rotating it without re-encrypting the store makes existing PAT records unreadable and requires users to reconnect.

The bot process must have write access to the PAT store path. The encrypted file is written atomically with restrictive file permissions. Raw PAT values are never written to logs or returned to the model.

## Discord user flow

1. Open `/plugin` and select GitHub.
2. Choose **GitHub App** for the recommended installation flow, or **Fine-grained PAT** to enter a personal token in the private Discord modal.
3. For PAT, submit the token once. CLOUZER calls GitHub `GET /user`; only a successful verification is stored.
4. Press **Perbarui status** to re-check the active credential.
5. Use **Putuskan** before changing from App to PAT or vice versa.

The UI derives connection state from the credential store, not a manually editable flag. Credentials are isolated by Discord user ID. A malformed or undecryptable PAT store fails closed.

## Tool and permission differences

| Capability | GitHub App | Fine-grained PAT |
|---|---:|---:|
| Verify account identity | Yes | Yes |
| List accessible repositories | Installation repositories | `/user/repos` |
| Read repository metadata, branches, files | Yes | Yes |
| Create branches and edit files | Yes, if App permissions allow | Yes, if PAT permissions allow |
| Expanded installation/Actions/PR/issue tool suite | Yes | Not exposed in PAT mode |
| Per-user credential isolation | Yes | Yes |

CLOUZER's own plugin access policy remains authoritative: Read-only blocks writes; write operations require explicit approval even when the user selected Allow All. Fine-grained PAT repository restrictions are an additional GitHub-side boundary, not a replacement for CLOUZER's policy.

## Operational notes

- Never paste a PAT into a normal Discord message or public channel; use only the private modal.
- Never ask users to share the encryption key.
- A PAT is not a substitute for the GitHub App and does not inherit its installation-scoped permission model.
- GitHub App remains the recommended method for the full GitHub integration.
- Adding environment variables or merging code does not update a running process. Apply the environment values and restart the X Systems bot only through the owner's controlled deployment process.
