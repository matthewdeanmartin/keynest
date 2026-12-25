# Project workflows, sprints 0.2 through 0.5

These are implementation milestones for a single maintainer. Keep the package version and release process independent.
Each sprint ends in a usable workflow with local tests. No plugins, new runtime dependencies, account service,
editor APIs, live cloud tests or coordinated changes to another project. The integration surface is TOML, text,
process arguments, environment variables and exit codes. Stop after 0.5.

## 0.2 • Everyday use

- Support hidden entry for set and direct generation into storage. Search by map path without reading values.
- Make previews safe for get, health and AWS setup. Protect imports, duplication and plaintext exports against
  accidental replacement. Keep single-key set an intentional edit.
- Mask quick entry, guard GUI collisions, filter maps and show the correct backend in launch instructions.

Acceptance check — previews issue no writes, show no stored values and require no prompt. A collision leaves the
destination intact unless explicitly approved. Existing run and explicit map paths still work.

## 0.3 • Adopt one environment at a time

- Discover dotenv files, distinguish templates, flag duplicates, conflicts and Git tracking where available.
  Offer ignore rules and rotation guidance. Keep the original files intact.
- Preview by default. Explicitly choose the source, destination and optionally keys. Generate a names-only contract
  for a new project and preserve existing project metadata. Verify imported values by reading them back.
- Provide a separate application smoke test procedure with the source removed by its owner. A successful storage
  check cannot establish whether an arbitrary application still reads a file.

Acceptance check — scan a fixture containing conflicting environments and a template. Only the chosen keys enter
the selected map. No secret bytes in reports, generated files or logs. No implicit cleanup or history edits.

## 0.4 • Make a checkout self-documenting

- Extend both existing TOML locations with typed key requirements, optional keys, public defaults, choices and hints.
- Report readiness with doctor. Prompt only for required missing or invalid entries in setup, saving once on success.
- Reject malformed contracts before writing or executing. Preserve the existing marker precedence and ordinary
  map commands. Share validation between the terminal and desktop.

Acceptance check — a fresh checkout can move from missing to ready. Cancelling halfway saves nothing. Check
malformed schemas, invalid values, public defaults and secret-free diagnostics.

## 0.5 • Launch a trusted task

- Define named argument arrays and explicit key lists. Launch from the root with a small base environment,
  only the requested values and the original exit status. Leave legacy run available for whole maps.
- Show the exact task, target and scope for review on every launch. No shell expansion or persistent trust database.
- Add a desktop dashboard for the current repository with adoption, readiness, setup and task launch.

Acceptance check — use a local child process as the integration test. Verify working directory, argument boundaries,
omitted credentials, defaults and exit status. Exercise refusal, dry run, changed definitions and the desktop with
an in-memory keyring. No external application is required.
