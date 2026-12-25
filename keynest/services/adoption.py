"""Inventory dotenv sources and adopt exactly one environment without modifying its files."""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404
from dataclasses import dataclass, field
from pathlib import Path

from keynest.backends.base import SecretBackend
from keynest.model import SecretMap
from keynest.services.contract import Contract, parse_contract
from keynest.services.dotenv_parser import DotenvParseResult, parse_dotenv_file
from keynest.services.quick import merge_values
from keynest.services.repo_context import MARKER_FILENAME, PYPROJECT_FILENAME, read_contract
from keynest.services.repo_tools import gitignore_suggestions

__all__ = ["Source", "adopt", "contract_text", "discover", "inventory", "write_contract"]

SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".tox", ".mypy_cache"}


@dataclass
class Source:
    """One candidate relative to the project root."""

    path: str
    parsed: DotenvParseResult | None = field(repr=False)
    status: str = "unknown"

    @property
    def template(self) -> bool:
        """Identify templates that supply names only."""
        parts = self.path.lower().rsplit("/", 1)[-1].split(".")
        return bool({"example", "sample", "template", "dist"}.intersection(parts))

    def names(self, keys: list[str] | None = None) -> list[str]:
        """Validate names before reporting or serializing them, including for templates."""
        if not self.parsed or not self.parsed.values or (keys and set(keys) - self.parsed.values.keys()):
            raise ValueError("Unreadable file, empty source or unknown keys in selection.")
        names = sorted(set(keys or self.parsed.values))
        parse_contract({"folder": "preview", "keys": {key: {} for key in names}})
        return names

    def select(self, keys: list[str] | None = None) -> dict[str, str]:
        """Never import placeholder values from templates."""
        if self.template or self.parsed is None:
            raise ValueError("Choose a non-template file or use --contract-only to extract names.")
        return {key: self.parsed.values[key] for key in self.names(keys)}


def git_status(root: Path, sources: list[Source]) -> None:
    """Check the index and ignore rules if Git is available. Never stage files or run hooks."""
    # Never search the working tree for an executable while inventorying a checkout.
    search = [entry for entry in os.get_exec_path() if os.path.isabs(entry) and not Path(entry).is_relative_to(root)]
    git = shutil.which("git", path=os.pathsep.join(search))
    if not git or not sources or Path(git).resolve().is_relative_to(root):
        return
    base = [git, "-c", "core.fsmonitor=false", "--literal-pathspecs", "-C", str(root)]
    paths = [item.path for item in sources]
    try:
        # Fixed Git subcommand with literal pathspecs after -- and an absolute executable.
        result = subprocess.run(  # nosec B603
            [*base, "ls-files", "-z", "--cached", "--", *paths],
            capture_output=True,
            check=True,
            timeout=5,
        )
        tracked = result.stdout.decode("utf-8").split("\0")
        ignored = subprocess.run(  # nosec B603
            [git, "-c", "core.fsmonitor=false", "-C", str(root), "check-ignore", "--stdin", "-z"],
            input=("\0".join(paths) + "\0").encode("utf-8"),
            capture_output=True,
            check=False,
            timeout=5,
        )
        if ignored.returncode not in (0, 1):
            return
        excluded = ignored.stdout.decode("utf-8").split("\0")
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return
    for item in sources:
        item.status = "TRACKED" if item.path in tracked else "ignored" if item.path in excluded else "untracked"


def discover(root: Path) -> list[Source]:
    """Find up to 200 regular dotenv files, excluding linked paths and nested repositories."""
    sources = []
    for parent, folders, files in os.walk(root):
        directory = Path(parent)
        folders[:] = sorted(
            name
            for name in folders
            if name not in SKIP
            and not (directory / name).is_symlink()
            and (directory / name).resolve() == directory / name
            and not (directory / name / ".git").exists()
        )
        for name in sorted(files):
            if name != ".env" and not name.startswith(".env.") and not name.endswith(".env"):
                continue
            path = directory / name
            if path.is_symlink() or not path.is_file() or path.resolve() != path:
                continue
            try:
                result = parse_dotenv_file(str(path)) if path.stat().st_size <= 1024 * 1024 else None
            except (OSError, UnicodeError):
                result = None
            sources.append(Source(path.relative_to(root).as_posix(), result))
            if len(sources) == 200:
                break
        if len(sources) == 200:
            break
    git_status(root, sources)
    return sources


def inventory(root: Path, sources: list[Source]) -> str:
    """Show file states, duplicate definitions and conflicting keys, never values."""
    lines = [f"Found {len(sources)} dotenv file(s) (limit 200)"]
    seen: dict[str, str] = {}
    duplicates: set[str] = set()
    conflicts: set[str] = set()
    for source in sources:
        data = source.parsed
        label = "template" if source.template else source.status
        if data is None:
            lines.append(f"{source.path!r}  {label}  unreadable or over 1 MiB")
            continue
        lines.append(f"{source.path!r}  {label}  {len(data.values)} key(s)  {len(data.warnings)} warning(s)")
        if source.template:
            continue
        conflicts.update(data.conflicts)
        for key, value in data.values.items():
            if key in seen:
                duplicates.add(key)
                if value != seen[key]:
                    conflicts.add(key)
            seen[key] = value
    if duplicates:
        lines.append("Repeated across files: " + ", ".join(sorted(duplicates)))
    if conflicts:
        lines.append("Conflicting definitions: " + ", ".join(sorted(conflicts)))
    if any(s.status == "TRACKED" and not s.template for s in sources):
        lines.append("Tracked dotenv file! Check history and rotate any exposed credentials.")
    ignore = root / ".gitignore"
    existing = ignore.read_text(encoding="utf-8") if ignore.is_file() and not ignore.is_symlink() else ""
    suggestions = gitignore_suggestions(existing)
    if suggestions:
        lines.append("Consider adding to .gitignore:\n" + "\n".join(suggestions))
    return "\n".join(lines)


def requirements_text(keys: list[str], prefix: str = "") -> str:
    """Generate TOML from validated names alone, with no inferred public defaults."""
    return "".join(f"\n[{prefix}keys.{key}]\nrequired = true\n" for key in sorted(keys))


def contract_text(folder: str, name: str, keys: list[str]) -> str:
    """Build a complete marker with names alone. Validate before inserting bare TOML identifiers."""
    parse_contract({"folder": folder, "default_map": name, "keys": {key: {} for key in keys}})
    return (
        f"folder = {json.dumps(folder, ensure_ascii=False)}\n"
        f"default_map = {json.dumps(name, ensure_ascii=False)}\n" + requirements_text(keys)
    )


def write_contract(root: Path, text: str) -> None:
    """Create a new file exclusively, leaving any existing metadata alone."""
    with (root / MARKER_FILENAME).open("x", encoding="utf-8") as handle:
        handle.write(text)


def adopt(
    root: Path,
    backend: SecretBackend,
    target: SecretMap,
    source: Source,
    contract: Contract | None,
    *,
    keys: list[str] | None = None,
    force: bool = False,
) -> str:
    """Merge, verify by reading back, and create a fresh marker only if none existed."""
    values = source.select(keys)
    text = contract_text(target.folder, target.name, list(values))
    if source.parsed and source.parsed.conflicts.intersection(values) and not force:
        raise ValueError("Conflicting definitions within source. Resolve them or use --force for last value.")
    marker = root / MARKER_FILENAME
    if contract is None and (marker.exists() or marker.is_symlink()):
        raise ValueError("Project marker changed. Review and retry.")
    merge_values(target, values, force=force)
    backend.put_secret_map(target)
    saved = backend.get_secret_map(target.folder, target.name)
    if any(saved.values.get(key) != value for key, value in values.items()):
        raise ValueError("Storage verification failed after writing. Keep the original file and check the map.")
    message = f"Verified {len(values)} key(s) in {target.path}. Original file unchanged."
    if contract is None:
        write_contract(root, text)
        return message + "\nCreated .keynest. Review required keys before committing."
    missing = sorted(values.keys() - contract.keys.keys())
    if missing:
        prefix = "tool.keynest." if read_contract(root / PYPROJECT_FILENAME) else ""
        message += "\nExisting settings preserved. Suggested additions:\n" + requirements_text(missing, prefix)
    return message
