# Quick Start

Install keynest with an isolated tool manager:

```console
uv tool install keynest
# or: pipx install keynest
```

Check the local credential store, then create a map:

```console
keynest health
keynest set my-app/dev DATABASE_URL "postgresql://localhost/app"
keynest set my-app/dev LOG_LEVEL info
keynest list
```

If these commands run inside a Git checkout, bare names such as `dev` use a folder derived from the repository. The
explicit `my-app/dev` path above is unchanged. See [repository-aware defaults](../repositories.md).

Use `keynest set my-app/dev API_TOKEN` for a hidden prompt or enter the value in `keynest-gui`. A command-line
value may remain in history. Already have a dotenv file? [Adopt the project](projects.md) to import it and generate
a checklist of required names.

Run an application with the map injected into its child environment:

```console
keynest run my-app/dev -- python app.py
```

The current shell is unchanged and keynest does not write a `.env` file. The child process receives the values and
must be trusted.

Other useful first commands:

```console
keynest lint my-app/dev
keynest redact-export my-app/dev
keynest print-code my-app/dev
keynest recent
```

For AWS, first read the [AWS guide](../aws.md), then select AWS on each command:

```console
keynest health --aws --profile personal --region us-east-1
keynest list --aws --profile personal --region us-east-1
```

Continue with the complete [CLI reference](cli.md), [GUI guide](gui.md), or [storage concepts](../concepts.md).
