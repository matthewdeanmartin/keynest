# From a checkout to a running project

Use these commands in a trusted Git checkout. They work from subdirectories. The repository carries a description of
the configuration, and your selected store holds the private values. The application receives ordinary environment
variables and needs no keynest dependency. You can also use the [project dashboard](gui.md).

## Adopt an existing project

Start with a preview. Pick **one** development environment so staging and production stay separate.

```console
keynest adopt
keynest adopt --file .env.local --map dev
keynest adopt --file .env.local --map dev --apply
keynest doctor
```

The scan looks for `.env`, `.env.*` and `*.env` under the root. It skips linked paths, nested repositories and
common dependency and build folders. The limit is 200 candidates, each up to 1 MiB of UTF-8 text. Templates such
as `.env.example` supply names only. When Git is available, keynest asks
it about tracking and ignore rules. Unknown status means you need to check yourself. This scan does not inspect
history. If a credential was committed, investigate exposure and rotate it.

File paths are relative to the repository root. Review the warnings and conflicting names. Keynest uses its
[dotenv parser](cli.md#import-env), so interpolation and framework-specific loading rules may differ from your app.
Repeat `--key` to import just part of a file.

```console
keynest adopt --file .env --key DATABASE_URL --key LOG_LEVEL --apply
```

Only `--apply` writes. Use `--force` with it to replace conflicting stored values or take the last conflicting
definition in a file. Unrelated stored keys remain intact. Keynest reads back the imported values to verify storage.
A failed verification can mean the map has already changed. Keep the source until you have checked the result.

With no existing project settings, adoption creates a `.keynest` marker listing selected names as required.
Review which ones are optional, public or needed only by a single command. Existing settings are preserved.
Review the suggested additions for undeclared keys. No source file, ignore rule or Git history is changed.

If you have only a template, extract its key names without reading or writing the secret store. This requires
a project without existing keynest settings. Omit `--apply` to preview the generated contract first.

```console
keynest adopt --file .env.example --contract-only --apply
keynest setup
```

**Verify your app separately.** In a clean checkout without the working dotenv files, use the same folder and map,
then run a trusted smoke test with `keynest run dev -- …` or a reviewed task. Confirm the app behaves as expected
before removing redundant plaintext copies. Keep a recovery plan for the original credentials. The local index
backup contains metadata only.

## Describe requirements and tasks

This complete `.keynest` example works with the CLI and desktop. For projects using `pyproject.toml`, put the
first two fields under `[tool.keynest]` and prefix each subsequent table with `tool.keynest.`, for example
`[tool.keynest.keys.DATABASE_URL]`. The higher-priority source supplies the entire contract. The two files never merge.

```toml
folder = "acme.payments"
default_map = "dev"

[keys.DATABASE_URL]
type = "postgres-url"
description = "Development database"

[keys.API_TOKEN]
obtain = "https://example.org/account/tokens"

[keys.LOG_LEVEL]
secret = false
default = "INFO"
choices = ["DEBUG", "INFO", "WARNING"]

[keys.SENTRY_DSN]
required = false
type = "url"

[tasks.serve]
command = ["uv", "run", "python", "app.py"]
keys = ["DATABASE_URL", "API_TOKEN", "LOG_LEVEL", "SENTRY_DSN"]

[tasks.test]
command = ["uv", "run", "pytest"]
keys = ["DATABASE_URL"]

[tasks.docs]
command = ["uv", "run", "mkdocs", "build"]
keys = []
```

- Use portable environment names, unique even when compared without regard to case.
- Keys default to required, secret strings. Supported types are `string`, `integer`, `json`, `url` and `postgres-url`.
  Validation checks syntax locally. It cannot establish whether credentials work.
- Only `secret = false` permits a public string default or a list of public string choices. A stored nonblank
  value takes precedence. Blank, whitespace-only and null values count as absent. Defaults apply to project tasks
  without being stored or changing the behavior of `run` or `get`.
- The description and obtain fields are displayed as hints. Keynest never visits a link. Review all public fields
  including descriptions, URLs, choices and command arguments for private information before committing.
- Unknown fields, undeclared task keys and malformed settings block project commands. Ordinary map commands retain
  their [repository fallback behavior](../repositories.md).

## Set up a fresh checkout

```console
keynest doctor
keynest setup
keynest doctor --map staging
```

Project commands use `default_map` or `dev`. Override it with `--map NAME` in the project folder. They require
repository detection. AWS is opt-in per command, for example `keynest doctor --aws --profile personal --region us-east-1`.

Doctor reports names and statuses. It returns 0 for ready and 1 for missing or invalid configuration. Setup prompts
privately for required repairs, then saves once. Cancelling or entering an invalid value discards pending answers.
An invalid optional value still fails validation. To correct one, use `keynest set dev SENTRY_DSN` or edit the map
in the GUI. Setup and doctor report the entire contract. A task checks only the keys it requests.

## Run a task

```console
keynest start --dry-run
keynest start
keynest start test --map dev
```

The default task name is `serve`. Each launch shows the argument array, working directory, destination map and
environment names for approval. Review the code in the checkout as well. An approved command can read or transmit
everything it receives and has your user permissions. A dry run launches nothing.

Keynest starts the process at the repository root, passes the listed arguments directly and returns the child's
exit status. There is no implicit shell, placeholder expansion or credential substitution in arguments. Use an
executable available on your machine. Tasks inherit a small set of system variables for executable lookup, home
directories, temporary files, locale, terminal and OS support. The preview lists their exact names. Declared variables
come from the selected map or public defaults. Missing optional keys are omitted. An empty key list needs no map read.

For trusted commands that need the full shell environment and all map values, continue using
`keynest run dev -- command`. It runs in your current directory. Neither launch mode isolates an untrusted program.
