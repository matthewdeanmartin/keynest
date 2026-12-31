"""Command-line entry point for keynest.

The CLI exists because Bash and automation need it. Per the product opinion,
``run`` is promoted harder than ``get`` (which is useful but dangerous).

Examples:
    keynest list
    keynest list --folder mastodon-mock
    keynest get mastodon-mock/dev DATABASE_URL
    keynest set mastodon-mock/dev DATABASE_URL "postgres://..."
    keynest run mastodon-mock/dev -- python app.py
    keynest print-code mastodon-mock/dev --language python
    keynest import-env mastodon-mock/dev .env
    keynest export-env mastodon-mock/dev .env --i-understand-this-is-less-safe
    keynest aws-policy --folder mastodon-mock
    keynest health
    keynest rename mastodon-mock/dev mastodon-mock/staging
    keynest delete mastodon-mock/old --yes
    keynest os-credentials
    keynest check-updates
    keynest upgrade
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from keynest import app, project_cli
from keynest.__about__ import __version__
from keynest.backends.base import BackendError, SecretBackend, SecretMapNotFound
from keynest.backends.registry import get_backend
from keynest.model import BackendId, SecretMapRef, key_warning, parse_path
from keynest.services import codegen, quick, repo_context, value_tools
from keynest.services.audit import AuditEvent, AuditLog
from keynest.services.aws_policy import generate_policy_json
from keynest.services.dotenv_parser import parse_dotenv_file, serialize_dotenv
from keynest.services.project import Project
from keynest.services.runner import run_with_secrets
from keynest.upgrade_integration import add_commands, run_command


def _backend_id(args: argparse.Namespace) -> BackendId:
    """Resolve the requested backend id from common args."""
    return "aws-secrets-manager" if getattr(args, "aws", False) else "os-keyring"


def _get_backend(args: argparse.Namespace) -> SecretBackend:
    """Build a backend from parsed args."""
    return get_backend(
        _backend_id(args),
        profile=getattr(args, "profile", None),
        region=getattr(args, "region", None),
    )


def _is_dry_run(args: argparse.Namespace) -> bool:
    """Return ``True`` if ``--dry-run`` was requested for this invocation."""
    return bool(getattr(args, "dry_run", False))


def _announce_dry_run(message: str) -> int:
    """Print a ``[dry-run]`` notice describing a skipped side effect; return 0."""
    print(f"[dry-run] {message}")
    return 0


def _repo_disabled(args: argparse.Namespace) -> bool:
    """Whether transparent repo defaulting is turned off for this invocation."""
    return bool(getattr(args, "no_repo", False)) or bool(os.environ.get("KEYNEST_NO_REPO"))


def _repo_ctx(args: argparse.Namespace) -> repo_context.RepoContext | None:
    """Return the detected repo context, or ``None`` if defaulting is disabled."""
    if _repo_disabled(args):
        return None
    return repo_context.detect()


def _resolve_path(args: argparse.Namespace, path: str, *, echo: bool = False) -> tuple[str, str]:
    """Parse ``path`` into ``(folder, name)``, defaulting to the detected repo.

    Resolution when a repo is detected and defaulting is enabled:

    * a *bare* name (no ``/``) resolves against the repo's default folder;
    * a *folder-only* path (e.g. ``my-folder/``) fills the name from the
      ``.keynest`` ``default_map``, if set.

    An explicit ``folder/name`` always wins. On ``echo``, the resolved logical
    path is printed to stderr so mutations are never silent.
    """
    ctx = _repo_ctx(args)
    raw = path.strip()
    trailing_slash = raw.endswith("/")
    stripped = raw.strip("/")
    # "folder/" (a folder with no name) vs a bare "name" with no slash at all.
    is_folder_only = trailing_slash and "/" not in stripped
    is_bare_name = not trailing_slash and "/" not in stripped and bool(stripped)

    if ctx is not None and is_bare_name:
        # Bare name -> the repo's default folder.
        folder, name = parse_path(f"{ctx.default_folder}/{stripped}")
        _echo_resolved(echo, folder, name)
        return folder, name

    if ctx is not None and ctx.default_map:
        if not stripped:
            # Empty path -> repo default folder + default_map name.
            folder, name = parse_path(f"{ctx.default_folder}/{ctx.default_map}")
            _echo_resolved(echo, folder, name)
            return folder, name
        if is_folder_only:
            # "some-folder/" -> fill the name from default_map.
            folder, name = parse_path(f"{stripped}/{ctx.default_map}")
            _echo_resolved(echo, folder, name)
            return folder, name

    return parse_path(path)


def _echo_resolved(echo: bool, folder: str, name: str) -> None:
    """Print the resolved logical path to stderr when ``echo`` is set."""
    if echo:
        print(f"→ /{folder}/{name}", file=sys.stderr)


# -- command implementations -------------------------------------------------


def cmd_list(args: argparse.Namespace) -> int:
    """List secret maps, optionally filtered by folder."""
    backend = _get_backend(args)
    refs = backend.list_secret_maps(args.folder)
    if args.search:
        refs = [ref for ref in refs if args.search.casefold() in ref.path.casefold()]
    if not refs:
        print("(no secret maps)")
        return 0
    for ref in refs:
        print(ref.path)
    return 0


def cmd_get(args: argparse.Namespace) -> int:
    """Print a single key's value (less safe than ``run``)."""
    folder, name = _resolve_path(args, args.path)
    backend = _get_backend(args)
    secret_map = backend.get_secret_map(folder, name)
    if args.key not in secret_map.values:
        print(f"Key not found: {args.key}", file=sys.stderr)
        return 2
    if _is_dry_run(args):
        return _announce_dry_run(f"would print {args.key} from {secret_map.path}")
    AuditLog().record(AuditEvent(action="get", backend=secret_map.backend, folder=folder, name=name, key=args.key))
    value = secret_map.values[args.key]
    print(value if value is not None else "")
    return 0


GENERATORS = {
    "password": value_tools.generate_password,
    "hex": value_tools.generate_hex_token,
    "base64": value_tools.generate_base64_token,
    "uuid": value_tools.generate_uuid,
}


def cmd_set(args: argparse.Namespace) -> int:
    """Set a single key in a secret map, creating the map if needed."""
    folder, name = _resolve_path(args, args.path, echo=True)
    backend = _get_backend(args)
    secret_map = quick.load_or_empty(backend, folder, name)
    warning = key_warning(args.key)
    if warning:
        print(f"Warning: {warning}", file=sys.stderr)
    if _is_dry_run(args):
        action = "replace" if args.key in secret_map.values else "add"
        return _announce_dry_run(f"would {action} {args.key} in {secret_map.path}")
    if args.command == "generate":
        if args.key in secret_map.values and not args.force:
            raise ValueError("Key already exists. Use --force to regenerate.")
        value = GENERATORS[args.kind]()
    else:
        value = args.value if args.value is not None else quick.hidden_input(f"{args.key}: ")
    quick.merge_values(secret_map, {args.key: value}, force=True)
    backend.put_secret_map(secret_map)
    print(f"Set {args.key} in {secret_map.path}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Run a command with the secret map injected into its environment."""
    folder, name = _resolve_path(args, args.path, echo=True)
    backend = _get_backend(args)
    secret_map = backend.get_secret_map(folder, name)
    if not args.command:
        print("No command given after '--'.", file=sys.stderr)
        return 2
    if _is_dry_run(args):
        keys = [key for key in secret_map.keys if secret_map.values[key] is not None]
        return _announce_dry_run(f"would launch with {len(keys)} injected var(s): {', '.join(keys)}")
    AuditLog().record(AuditEvent(action="run", backend=secret_map.backend, folder=folder, name=name))
    return run_with_secrets(secret_map, list(args.command))


def cmd_delete(args: argparse.Namespace) -> int:
    """Delete a secret map after confirmation (or ``--yes``)."""
    folder, name = _resolve_path(args, args.path, echo=True)
    backend = _get_backend(args)
    backend.get_secret_map(folder, name)  # Fail fast (exit 2) before prompting.
    if _is_dry_run(args):
        return _announce_dry_run(f"would delete /{folder}/{name}")
    if not args.yes:
        answer = input(f"Delete /{folder}/{name}? This cannot be undone. [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Aborted.")
            return 1
    backend.delete_secret_map(folder, name)
    print(f"Deleted /{folder}/{name}")
    return 0


def cmd_rename(args: argparse.Namespace) -> int:
    """Rename or move a secret map, preserving values and metadata."""
    backend = _get_backend(args)
    old = SecretMapRef(_backend_id(args), *_resolve_path(args, args.path))
    new = SecretMapRef(_backend_id(args), *_resolve_path(args, args.new_path))
    if new == old:
        print("Source and destination are the same; nothing to do.")
        return 0
    if _is_dry_run(args):
        return _announce_dry_run(f"would rename {old.path} to {new.path}")
    backend.rename_secret_map(old, new)
    print(f"Renamed {old.path} to {new.path}")
    return 0


def cmd_os_credentials(args: argparse.Namespace) -> int:
    """List OS credentials from other apps (names only; values are never read)."""
    # Imported lazily to mirror the other backend-specific commands.
    from keynest.backends.os_keyring import OsKeyringBackend  # pylint: disable=import-outside-toplevel

    _ = args
    creds = OsKeyringBackend().list_raw_credentials()
    if not creds:
        print("(no other OS credentials found, or this keyring cannot be enumerated)")
        return 0
    for cred in creds:
        suffix = f"  {cred.username}" if cred.username else ""
        print(f"{cred.service}{suffix}")
    print(f"{len(creds)} credential(s); names only - keynest never reads their values.", file=sys.stderr)
    return 0


def cmd_print_code(args: argparse.Namespace) -> int:
    """Print a generated code snippet for the secret map."""
    folder, name = _resolve_path(args, args.path)
    backend = _get_backend(args)
    secret_map = backend.get_secret_map(folder, name)
    snippets = codegen.all_snippets(secret_map)
    if args.language:
        wanted = args.language.lower()
        snippets = [s for s in snippets if s.language == wanted or wanted in s.title.lower()]
        if not snippets:
            print(f"No snippet for language: {args.language}", file=sys.stderr)
            return 2
    for snippet in snippets:
        print(f"# {snippet.title}")
        print(snippet.code)
        print()
    return 0


def cmd_import_env(args: argparse.Namespace) -> int:
    """Import a ``.env`` file into a secret map."""
    folder, name = _resolve_path(args, args.path, echo=True)
    result = parse_dotenv_file(args.file)
    for warning in result.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    backend = _get_backend(args)
    secret_map = quick.load_or_empty(backend, folder, name)
    if _is_dry_run(args):
        keys = ", ".join(sorted(result.values)) or "(none)"
        return _announce_dry_run(f"would import {len(result.values)} key(s) into {secret_map.path}: {keys}")
    quick.merge_values(secret_map, result.values, force=args.force)
    backend.put_secret_map(secret_map)
    print(f"Imported {len(result.values)} key(s) into {secret_map.path}")
    return 0


def cmd_export_env(args: argparse.Namespace) -> int:
    """Export a secret map to a ``.env`` file (requires the scary flag)."""
    if not args.i_understand_this_is_less_safe:
        print(
            "Refusing to export. Exporting writes plaintext secrets to disk.\n"
            "Prefer `keynest run` or generated SDK code. To proceed anyway, pass\n"
            "--i-understand-this-is-less-safe.",
            file=sys.stderr,
        )
        return 2
    folder, name = _resolve_path(args, args.path, echo=True)
    backend = _get_backend(args)
    secret_map = backend.get_secret_map(folder, name)
    if _is_dry_run(args):
        return _announce_dry_run(f"would write {len(secret_map.values)} key(s) to {args.file} (plaintext)")
    if os.path.lexists(args.file) and not args.force:
        raise ValueError("Destination already exists. Use --force to overwrite.")
    with open(args.file, "w" if args.force else "x", encoding="utf-8") as handle:
        handle.write(serialize_dotenv(secret_map.values))
    AuditLog().record(AuditEvent(action="export-env", backend=secret_map.backend, folder=folder, name=name))
    print(f"Wrote {len(secret_map.values)} key(s) to {args.file} (plaintext).")
    return 0


def cmd_aws_policy(args: argparse.Namespace) -> int:
    """Generate a least-privilege IAM policy for keynest-managed secrets."""
    region = args.region
    account = args.account_id
    if not account or not region:
        try:
            # Imported lazily so non-AWS commands never require boto3 credentials.
            from keynest.backends.aws_secrets_manager import (  # pylint: disable=import-outside-toplevel
                AwsSecretsManagerBackend,
            )

            backend = AwsSecretsManagerBackend(profile=args.profile, region=region)
            identity = backend.caller_identity()
            account = account or identity.get("Account") or "<account-id>"
            region = region or backend.region or "us-east-1"
        except Exception as exc:  # pylint: disable=broad-exception-caught
            print(f"Could not auto-detect AWS identity ({exc}).", file=sys.stderr)
            account = account or "<account-id>"
            region = region or "<region>"
    print(generate_policy_json(region, account, folder=args.folder, allow_delete=args.allow_delete))
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    """Check backend connectivity."""
    if args.dry_run:
        return _announce_dry_run(f"would check connectivity to {_backend_id(args)}")
    rc = 0
    backend_ids: list[BackendId] = ["aws-secrets-manager"] if args.aws else ["os-keyring"]
    for backend_id in backend_ids:
        backend = get_backend(backend_id, profile=args.profile, region=args.region)
        status = backend.test_connection()
        marker = "ok " if status.ok else "FAIL"
        print(f"[{marker}] {backend_id}: {status.detail}")
        if not status.ok:
            rc = 1
    return rc


def cmd_aws_setup(args: argparse.Namespace) -> int:
    """Run the AWS Secrets Manager setup wizard interactively."""
    # Imported lazily so non-AWS commands never require boto3.
    from keynest.services.aws_wizard import AwsSetupWizard  # pylint: disable=import-outside-toplevel

    if args.dry_run:
        return _announce_dry_run("would check AWS identity, list, create and schedule deletion of a test secret")
    wizard = AwsSetupWizard(profile=args.profile, region=args.region)
    if not args.yes:
        print(
            "This wizard will check your AWS identity, probe ListSecrets, and create\n"
            f"then schedule deletion of a throwaway secret at devsecrets/default/test.\n"
            f"Profile: {args.profile or '(default chain)'}  Region: {args.region or '(resolved)'}\n"
        )
        if input("Proceed? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Aborted.")
            return 1

    rc = 0
    for step in wizard.run_all(allow_delete_in_policy=args.allow_delete):
        marker = "ok  " if step.ok else "FAIL"
        print(f"[{marker}] {step.name}: {step.detail}")
        if step.name == "policy" and step.ok:
            print("\n--- Suggested IAM policy ---")
            print(step.data["policy"])
        if not step.ok:
            rc = 1
    return rc


def cmd_diff(args: argparse.Namespace) -> int:
    """Show the key-level diff between two secret maps."""
    from keynest.services import maptools  # pylint: disable=import-outside-toplevel

    backend = _get_backend(args)
    left = backend.get_secret_map(*_resolve_path(args, args.left))
    right = backend.get_secret_map(*_resolve_path(args, args.right))
    diff = maptools.diff_maps(left, right)
    print(f"{left.path} -> {right.path}")
    for key in diff.added:
        print(f"  + {key}")
    for key in diff.removed:
        print(f"  - {key}")
    for key in diff.changed:
        print(f"  ~ {key}")
    if not diff.has_changes:
        print("  (identical keys and values)")
    return 0


def cmd_lint(args: argparse.Namespace) -> int:
    """Lint a secret map's key names and value hygiene."""
    from keynest.services import maptools  # pylint: disable=import-outside-toplevel

    backend = _get_backend(args)
    secret_map = backend.get_secret_map(*_resolve_path(args, args.path))
    findings = maptools.lint_map(secret_map)
    if not findings:
        print(f"{secret_map.path}: clean")
        return 0
    for finding in findings:
        print(f"{secret_map.path}: {finding.key}: {finding.message}")
    return 1


def cmd_stale(args: argparse.Namespace) -> int:
    """List secret maps not updated within the staleness window."""
    from keynest.services import maptools  # pylint: disable=import-outside-toplevel
    from keynest.services.index_store import IndexStore  # pylint: disable=import-outside-toplevel

    index = IndexStore()
    stale_any = False
    for item in sorted(index.items(), key=lambda i: (i.folder, i.name)):
        if maptools.is_stale(item.updated_at, stale_days=args.days):
            stale_any = True
            age = maptools.age_in_days(item.updated_at)
            age_text = f"{age:.0f}d" if age is not None else "unknown"
            print(f"/{item.folder}/{item.name}  (age: {age_text}, updated: {item.updated_at or 'never'})")
    if not stale_any:
        print(f"No maps older than {args.days} days.")
    return 0


def cmd_redact_export(args: argparse.Namespace) -> int:
    """Print a redacted JSON view of a secret map (safe to share)."""
    from keynest.services import maptools  # pylint: disable=import-outside-toplevel

    backend = _get_backend(args)
    secret_map = backend.get_secret_map(*_resolve_path(args, args.path))
    print(maptools.export_redacted_json(secret_map))
    return 0


def cmd_duplicate(args: argparse.Namespace) -> int:
    """Duplicate a secret map under a new name (and optional folder)."""
    from keynest.services import maptools  # pylint: disable=import-outside-toplevel

    backend = _get_backend(args)
    source = backend.get_secret_map(*_resolve_path(args, args.path, echo=True))
    copy = maptools.duplicate_map(source, args.new_name, new_folder=args.folder)
    if _is_dry_run(args):
        return _announce_dry_run(f"would duplicate {source.path} to {copy.path} ({len(copy.values)} key(s))")
    if args.force:
        backend.put_secret_map(copy)
    else:
        backend.create_secret_map(copy)
    print(f"Duplicated {source.path} to {copy.path}")
    return 0


def cmd_recent(args: argparse.Namespace) -> int:
    """Show recent (non-secret) usage events from the audit log."""
    events = AuditLog().events(limit=args.limit)
    if not events:
        print("(no audit events)")
        return 0
    for event in events:
        key = f" {event.key}" if event.key else ""
        print(f"{event.timestamp}  {event.action:<12} /{event.folder}/{event.name}{key}  [{event.backend}]")
    return 0


def cmd_diagnostics(args: argparse.Namespace) -> int:
    """Print environment and store diagnostics (keyring backend, paths, health)."""
    from keynest.services import diagnostics  # pylint: disable=import-outside-toplevel

    _ = args
    for line in diagnostics.collect().as_lines():
        print(line)
    return 0


def cmd_backup_index(args: argparse.Namespace) -> int:
    """Back up the non-secret local index to a timestamped file."""
    from keynest.services.index_store import IndexStore  # pylint: disable=import-outside-toplevel

    index = IndexStore()
    if _is_dry_run(args):
        return _announce_dry_run(f"would back up index at {index.path}")
    destination = index.backup()
    if destination is None:
        print("No index file to back up.")
        return 0
    print(f"Backed up index to {destination}")
    return 0


def cmd_init_repo(args: argparse.Namespace) -> int:
    """Write a ``.keynest`` marker so this repo maps to an explicit folder.

    The marker is secret-free (it only records a folder and optional default map
    name) and is safe to commit. Without ``--folder`` the folder is inferred
    from the repo's remote identity.
    """
    ctx = repo_context.detect()
    if ctx is None:
        print("Not inside a git repository; nothing to initialize.", file=sys.stderr)
        return 2

    folder = args.folder or ctx.default_folder
    marker_path = ctx.root / repo_context.MARKER_FILENAME
    if marker_path.exists() and not args.force:
        print(f"{marker_path} already exists; pass --force to overwrite.", file=sys.stderr)
        return 2

    if _is_dry_run(args):
        target = f"folder={folder}" + (f", default_map={args.default_map}" if args.default_map else "")
        return _announce_dry_run(f"would write {marker_path} ({target})")

    try:
        written = repo_context.write_marker(ctx.root, folder, default_map=args.default_map)
    except repo_context.MarkerError as exc:
        print(f"Refusing to write marker: {exc}", file=sys.stderr)
        return 2
    print(f"Wrote {written} (folder=/{folder}). Safe to commit; contains no secrets.")
    return 0


# -- parser ------------------------------------------------------------------


def cmd_gui(_args: argparse.Namespace) -> int:
    """Open the same workbench as the keynest-gui console script."""
    return app.main()


def build_parser() -> argparse.ArgumentParser:
    """Build the argparse parser for the keynest CLI."""
    parser = argparse.ArgumentParser(
        prog="keynest",
        description=(
            "Developer secret workbench: a pure-Python keystore with GUI and CLI for OS keyring and AWS Secrets Manager"
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--aws", action="store_true", help="Use the AWS Secrets Manager backend.")
    common.add_argument("--profile", help="AWS profile name (AWS backend).")
    common.add_argument("--region", help="AWS region (AWS backend).")
    common.add_argument(
        "--dry-run",
        action="store_true",
        help="Describe side effects without performing them (for smoke tests).",
    )
    common.add_argument(
        "--no-repo",
        action="store_true",
        help="Disable transparent repo folder defaulting for this invocation.",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("gui", help="Open the Tkinter secret workbench.").set_defaults(func=cmd_gui)

    p_list = sub.add_parser("list", parents=[common], help="List secret maps.")
    p_list.add_argument("--folder", help="Filter by folder.")
    p_list.add_argument("--search", help="Match part of a folder or map name, ignoring case.")
    p_list.set_defaults(func=cmd_list)

    p_get = sub.add_parser("get", parents=[common], help="Print one key (less safe than run).")
    p_get.add_argument("path", help="folder/name path.")
    p_get.add_argument("key", help="Key name to read.")
    p_get.set_defaults(func=cmd_get)

    p_set = sub.add_parser("set", parents=[common], help="Set one key.")
    p_set.add_argument("path", help="folder/name path.")
    p_set.add_argument("key", help="Key name.")
    p_set.add_argument("value", nargs="?", help="Omit for hidden entry.")
    p_set.set_defaults(func=cmd_set)

    generate = sub.add_parser(
        "generate", parents=[common], help="Generate and store a new value without displaying it."
    )
    generate.add_argument("path")
    generate.add_argument("key")
    generate.add_argument("--kind", choices=sorted(GENERATORS), default="password")
    generate.set_defaults(func=cmd_set)

    p_run = sub.add_parser("run", parents=[common], help="Run a command with secrets injected.")
    p_run.add_argument("path", help="folder/name path.")
    p_run.add_argument("command", nargs=argparse.REMAINDER, help="-- command [args...]")
    p_run.set_defaults(func=cmd_run)

    p_del = sub.add_parser("delete", parents=[common], help="Delete a secret map (asks for confirmation).")
    p_del.add_argument("path", help="folder/name path.")
    p_del.add_argument("--yes", action="store_true", help="Skip the confirmation prompt.")
    p_del.set_defaults(func=cmd_delete)

    p_ren = sub.add_parser("rename", parents=[common], help="Rename or move a secret map.")
    p_ren.add_argument("path", help="Current folder/name path.")
    p_ren.add_argument("new_path", help="New folder/name path.")
    p_ren.set_defaults(func=cmd_rename)

    p_oscreds = sub.add_parser(
        "os-credentials",
        help="List OS credentials from other apps (names only; values are never read).",
    )
    p_oscreds.set_defaults(func=cmd_os_credentials)

    p_code = sub.add_parser("print-code", parents=[common], help="Print generated code snippets.")
    p_code.add_argument("path", help="folder/name path.")
    p_code.add_argument("--language", help="Filter by language (python, bash, java, ...).")
    p_code.set_defaults(func=cmd_print_code)

    p_imp = sub.add_parser("import-env", parents=[common], help="Import a .env file.")
    p_imp.add_argument("path", help="folder/name path.")
    p_imp.add_argument("file", help="Path to the .env file.")
    p_imp.set_defaults(func=cmd_import_env)

    p_exp = sub.add_parser("export-env", parents=[common], help="Export to .env (less safe).")
    p_exp.add_argument("path", help="folder/name path.")
    p_exp.add_argument("file", help="Destination .env path.")
    p_exp.add_argument(
        "--i-understand-this-is-less-safe",
        action="store_true",
        help="Required acknowledgement to write plaintext secrets to disk.",
    )
    p_exp.set_defaults(func=cmd_export_env)

    p_pol = sub.add_parser("aws-policy", parents=[common], help="Generate an IAM policy.")
    p_pol.add_argument("--folder", help="Scope the policy to one folder.")
    p_pol.add_argument("--account-id", help="AWS account id (auto-detected if omitted).")
    p_pol.add_argument("--allow-delete", action="store_true", help="Include delete/restore actions.")
    p_pol.set_defaults(func=cmd_aws_policy)

    p_health = sub.add_parser("health", parents=[common], help="Check backend connectivity.")
    p_health.set_defaults(func=cmd_health)

    p_setup = sub.add_parser("aws-setup", parents=[common], help="Run the AWS setup wizard.")
    p_setup.add_argument("--yes", action="store_true", help="Skip the confirmation prompt.")
    p_setup.add_argument("--allow-delete", action="store_true", help="Include delete/restore actions in the policy.")
    p_setup.set_defaults(func=cmd_aws_setup)

    p_diff = sub.add_parser("diff", parents=[common], help="Diff two secret maps (keys only).")
    p_diff.add_argument("left", help="Baseline folder/name path.")
    p_diff.add_argument("right", help="Comparison folder/name path.")
    p_diff.set_defaults(func=cmd_diff)

    p_lint = sub.add_parser("lint", parents=[common], help="Lint key names and value hygiene.")
    p_lint.add_argument("path", help="folder/name path.")
    p_lint.set_defaults(func=cmd_lint)

    p_stale = sub.add_parser("stale", parents=[common], help="List stale (old) secret maps.")
    p_stale.add_argument("--days", type=int, default=90, help="Staleness threshold in days (default 90).")
    p_stale.set_defaults(func=cmd_stale)

    p_red = sub.add_parser("redact-export", parents=[common], help="Print a redacted JSON view.")
    p_red.add_argument("path", help="folder/name path.")
    p_red.set_defaults(func=cmd_redact_export)

    p_dup = sub.add_parser("duplicate", parents=[common], help="Duplicate a secret map.")
    p_dup.add_argument("path", help="Source folder/name path.")
    p_dup.add_argument("new_name", help="Name for the duplicate.")
    p_dup.add_argument("--folder", help="Destination folder (default: same as source).")
    p_dup.set_defaults(func=cmd_duplicate)
    for writer in (generate, p_imp, p_exp, p_dup):
        writer.add_argument("--force", action="store_true", help="Allow replacing an existing destination or key.")

    p_recent = sub.add_parser("recent", parents=[common], help="Show recent usage audit events.")
    p_recent.add_argument("--limit", type=int, default=20, help="Max events to show (default 20).")
    p_recent.set_defaults(func=cmd_recent)

    p_diag = sub.add_parser("diagnostics", parents=[common], help="Show environment diagnostics.")
    p_diag.set_defaults(func=cmd_diagnostics)

    p_backup = sub.add_parser("backup-index", parents=[common], help="Back up the local non-secret index.")
    p_backup.set_defaults(func=cmd_backup_index)

    p_init = sub.add_parser(
        "init-repo",
        parents=[common],
        help="Write a secret-free .keynest marker mapping this repo to a folder.",
    )
    p_init.add_argument("--folder", help="Folder to record (default: inferred from the repo).")
    p_init.add_argument("--default-map", dest="default_map", help="Default map name when only a folder is given.")
    p_init.add_argument("--force", action="store_true", help="Overwrite an existing .keynest.")
    p_init.set_defaults(func=cmd_init_repo)

    project_cli.add_project_commands(sub, common)
    add_commands(sub)

    return parser


def _normalize_run_argv(argv: Sequence[str]) -> list[str]:
    """Prepare argv for the ``run`` subcommand.

    Two adjustments are needed because ``run`` collects its command via
    ``argparse.REMAINDER``, which greedily swallows everything after the path:

    1. Move a ``--dry-run`` flag that appears after ``run`` to just before the
       path, so argparse parses it as the option (not part of the command).
    2. Leave child options after the ``--`` separator to argparse.
    """
    args = list(argv)
    if not args or args[0] != "run":
        return args
    boundary = args.index("--") if "--" in args else len(args)
    if "--dry-run" in args[1:boundary]:
        args.remove("--dry-run")
        args.insert(1, "--dry-run")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Run the keynest CLI and return a process exit code."""
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(_normalize_run_argv(raw))
    if (result := run_command(args)) is not None:
        return int(result)
    try:
        if getattr(args, "project", False):
            ctx = _repo_ctx(args)
            if ctx is None:
                raise ValueError("Project commands require an active Git checkout with repo detection enabled.")
            return project_cli.execute(args, Project.open(ctx, _get_backend(args), args.map_name))
        return int(args.func(args))
    except SecretMapNotFound as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (EOFError, KeyboardInterrupt):
        print("Cancelled.", file=sys.stderr)
        return 1
    except (BackendError, ValueError, OSError) as exc:
        label = "Backend error" if isinstance(exc, BackendError) else "Error"
        print(f"{label}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
