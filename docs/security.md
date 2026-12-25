# Security model and limitations

keynest is designed to reduce accidental plaintext files, commits, shell exports, and casual on-screen exposure. It
does not create a security boundary against code already running with your user or AWS identity.

## What keynest does

- Delegates local value protection to the OS credential store through Python `keyring`.
- Stores AWS values in Secrets Manager rather than a local index.
- Keeps local listing metadata separate from values.
- Masks values in the GUI, redacts reports by default, and auto-clears GUI clipboard copies after 30 seconds when the
  clipboard has not changed.
- Injects values only into the selected child environment for `run`, without creating a file.
- Requires an explicit acknowledgement before `.env` export.
- Records selected activity without recording values.
- Retains and displays only credential identifiers when discovering native-store entries.

## What keynest does not protect against

- Malware, debuggers, memory inspection, injected Python code, or another process running with sufficient authority.
- A compromised unlocked desktop, OS account, AWS identity, dependency, child process, shell, terminal, or clipboard.
- A child process logging or transmitting environment variables.
- Terminal history and process inspection when a value is supplied to `keynest set` as an argument.
- Plaintext created with `get`, `export-env`, generated snippets, manual copy, backups made outside keynest, or the
  consumer application.
- Loss of the native credential store. The local index backup contains no values.

Native credential stores may protect stored blobs at rest for the signed-in user, but keynest does not gain exclusive
ownership of them. On supported backends it can enumerate service and username attributes for both keynest and
non-keynest entries; the optional GUI view exposes those names read-only. macOS and Linux enumeration avoids
requesting secret data. Windows `CredEnumerate` may return credential blobs in its native result even though keynest
ignores them and retains only names. This behavior should not be mistaken for an OS access-control guarantee. See
[credential discovery](concepts.md#credential-discovery).

## Local files

By default, keynest writes `~/.devsecrets/index.json` and `~/.devsecrets/audit.log`. Neither is intended to contain
values, but both reveal potentially sensitive metadata: project names, key names, use times, and activity. Protect
them with normal user-account permissions and avoid committing the directory. `DEVSECRETS_HOME` changes the location.

The application does not currently enforce or repair restrictive permissions on these files. Index backup makes
another metadata copy beside the original.

Repository settings are public to everyone who can read the checkout. Generated contracts include names only.
Keep actual credentials out of defaults, arguments, URLs and hints. Keynest checks the schema but cannot tell if
a literal is truly public. Git remote identity comes from `.git/config` with embedded HTTPS credentials scrubbed
from diagnostics.

`start` limits environment injection to declared task keys and a small system environment. Review the map,
arguments and checkout every time. The task can read files and access other resources as your OS user.
A child can pass its environment to descendants. Neither the approval prompt nor filtering is a sandbox.
See [project workflows](usage/projects.md) for scope and migration checks.

## Safer operating habits

1. Prefer `keynest run` over `get`, shell export, or `.env` export.
1. Use the GUI or omit the value in `keynest set dev TOKEN` for a hidden prompt.
1. Run only trusted child commands and keep dependencies current.
1. Scope AWS permissions to the required `devsecrets` prefix and profile; review KMS and CloudTrail configuration.
1. Lock the desktop, use OS disk protection, and treat clipboard/history capture tools as part of the threat model.
1. Use a dedicated team secret manager when access sharing, revocation, approvals, rotation, or tamper-resistant audit
   is required.

For private vulnerability reporting and supported-version policy, see the repository's
[Security Policy](https://github.com/matthewdeanmartin/keynest/blob/main/SECURITY.md).
