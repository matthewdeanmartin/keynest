"""Terminal workflows for one checkout. Keep the storage CLI independent of project tasks."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from keynest.services import adoption, quick
from keynest.services.project import Project

__all__ = ["add_project_commands", "execute"]


def add_project_commands(
    sub: argparse._SubParsersAction[argparse.ArgumentParser], common: argparse.ArgumentParser
) -> None:
    """Register project workflows alongside existing map commands."""
    for command, help_text in (
        ("adopt", "Inventory dotenv files and optionally import one."),
        ("doctor", "Check the active project's requirements."),
        ("setup", "Prompt for missing or invalid required keys."),
        ("start", "Review and launch a named project task."),
    ):
        parser = sub.add_parser(command, help=help_text, parents=[common])
        parser.add_argument("--map", dest="map_name", help="Map in the repo folder (marker default or dev).")
        if command == "adopt":
            parser.add_argument("--file", help="One discovered dotenv path relative to the project root.")
            parser.add_argument("--key", action="append", help="Only import this key (repeatable).")
            parser.add_argument("--contract-only", action="store_true", help="Extract names, including from templates.")
            parser.add_argument("--apply", action="store_true", help="Write the reviewed selection and verify storage.")
            parser.add_argument(
                "--force", action="store_true", help="Replace conflicting values with the last definition."
            )
        if command == "start":
            parser.add_argument("task", nargs="?", default="serve", help="Task name (default: serve).")
        parser.set_defaults(project=True)


def adopt(args: argparse.Namespace, project: Project) -> int:
    """Inventory first. Never pick a production or local source implicitly."""
    sources = adoption.discover(project.root)
    print(adoption.inventory(project.root, sources))
    if not args.file:
        if args.apply or args.key or args.contract_only:
            raise ValueError("Select one source using --file PATH.")
        print("Preview a source with keynest adopt --file .env")
        return 0
    path = Path(args.file).as_posix()
    source = next((item for item in sources if item.path == path), None)
    if source is None:
        raise ValueError("Choose a discovered path relative to the project root.")
    if args.contract_only:
        if project.contract:
            raise ValueError("Existing project settings preserved. Edit the requirements there.")
        text = adoption.contract_text(project.folder, project.name, source.names(args.key))
        print(text)
        if args.apply and not args.dry_run:
            adoption.write_contract(project.root, text)
            print("Created .keynest. Run keynest setup to supply your values.")
        else:
            print("[dry-run] Use --apply to create .keynest without importing values.")
        return 0
    values = source.select(args.key)
    target = project.load()
    print(f"{path!r} -> {target.path} ({target.backend}): {', '.join(sorted(values))}")
    conflicts = sorted(k for k, v in values.items() if k in target.values and target.values[k] != v)
    if conflicts:
        print("Would replace: " + ", ".join(conflicts))
    print("Preserve existing settings." if project.contract else "Create .keynest with required key names only.")
    if args.dry_run or not args.apply:
        print("[dry-run] No changes. Use --apply to import and verify.")
        return 0
    print(
        adoption.adopt(project.root, project.backend, target, source, project.contract, keys=args.key, force=args.force)
    )
    return 0


def execute(args: argparse.Namespace, project: Project) -> int:
    """Run one project action; only an explicit confirmation launches reviewed code."""
    if args.command == "adopt":
        return adopt(args, project)
    contract = project.settings()
    if args.command == "start":
        launch = project.prepare(args.task)
        print(launch.preview(), file=sys.stderr)
        if args.dry_run:
            print("[dry-run] No process launched.")
            return 0
        if input("Trust this project and run this command? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
        return launch.start().wait()
    if args.command == "setup" and not args.dry_run:
        print(f"Setting up /{project.folder}/{project.name} ({project.backend.backend_id})")
        target = project.setup(quick.hidden_input)
    else:
        target = project.load()
    print(contract.report(target))
    if args.command == "setup" and args.dry_run:
        print("[dry-run] Would prompt for required repairs only.")
        return 0
    return int(bool(contract.problems(target)))
