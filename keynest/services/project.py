"""Shared project workflows for terminal and desktop."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from keynest.backends.base import SecretBackend
from keynest.model import SecretMap, normalize_folder
from keynest.services import repo_context
from keynest.services.audit import AuditEvent, AuditLog
from keynest.services.contract import Contract, Task, setup_values
from keynest.services.quick import load_or_empty, merge_values

__all__ = ["Launch", "Project"]

BASE_NAMES = {
    "PATH",
    "HOME",
    "USER",
    "USERPROFILE",
    "USERNAME",
    "HOMEDRIVE",
    "HOMEPATH",
    "LANG",
    "LC_ALL",
    "TERM",
    "TMP",
    "TEMP",
    "TMPDIR",
    "SYSTEMROOT",
    "WINDIR",
    "PATHEXT",
    "COMSPEC",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMFILES",
    "PROGRAMDATA",
    "PYTHONUTF8",
}


@dataclass
class Launch:
    """Snapshot the exact command and environment being approved."""

    root: Path
    target: SecretMap = field(repr=False)
    task: Task
    environment: dict[str, str] = field(repr=False)
    injected: list[str]

    def preview(self) -> str:
        """Review the repository command and key names without interpolating values."""
        return "\n".join(
            [
                f"Project: {str(self.root)!r}",
                f"Map: {self.target.path} ({self.target.backend})",
                f"Arguments: {json.dumps(self.task.command)}",
                "Inject: " + (", ".join(self.injected) or "(none)"),
                "Inherit: " + (", ".join(sorted(self.environment.keys() - set(self.injected))) or "(none)"),
            ]
        )

    def start(self) -> subprocess.Popen[bytes]:
        """Launch the locally approved snapshot without shell interpolation."""
        AuditLog().record(AuditEvent("start", self.target.backend, self.target.folder, self.target.name))
        return subprocess.Popen(self.task.command, cwd=self.root, env=self.environment)  # nosec B603


@dataclass
class Project:
    """One explicit project session with a selected backend and environment."""

    root: Path
    contract: Contract | None
    backend: SecretBackend
    folder: str
    name: str

    @classmethod
    def open(cls, ctx: repo_context.RepoContext, backend: SecretBackend, name: str | None = None) -> Project:
        """Re-read project settings on each action, refusing invalid overrides."""
        contract = repo_context.project_contract(ctx.root)
        folder = normalize_folder(contract.folder) if contract else ctx.default_folder
        selected = name if name is not None else (contract.default_map if contract else None) or "dev"
        if "/" in folder or "/" in selected or not selected.strip() or not selected.isprintable():
            raise ValueError("Use a single folder and a non-empty map name without slashes.")
        return cls(ctx.root, contract, backend, folder, selected.strip())

    def settings(self) -> Contract:
        """Require a project contract for actions that depend on it."""
        if self.contract is None or not (self.contract.keys or self.contract.tasks):
            raise ValueError("No project requirements or tasks. Run keynest adopt or declare keys in your marker.")
        return self.contract

    def load(self) -> SecretMap:
        """Read the selected map without requiring it to exist yet."""
        return load_or_empty(self.backend, self.folder, self.name)

    def setup(self, prompt: Callable[[str], str | None]) -> SecretMap:
        """Repair required keys, preserving unrelated values and metadata."""
        contract = self.settings()
        target = self.load()
        values = setup_values(contract, target, prompt)
        if values:
            merge_values(target, values, force=True)
            self.backend.put_secret_map(target)
        return target

    def prepare(self, label: str) -> Launch:
        """Validate only the task's declared subset and omit ambient credentials."""
        contract = self.settings()
        if label not in contract.tasks:
            raise ValueError("Unknown task. Available: " + (", ".join(contract.tasks) or "(none)"))
        task = contract.tasks[label]
        target = self.load() if task.keys else SecretMap(self.backend.backend_id, self.folder, self.name)
        problems = contract.problems(target, task.keys)
        if problems:
            raise ValueError("Task blocked. " + ", ".join(f"{k}: {v}" for k, v in problems.items()))
        excluded = {key.upper() for key in (*contract.keys, *target.values)}
        env = {k: v for k, v in os.environ.items() if k.upper() in BASE_NAMES - excluded}
        injected = []
        for key in task.keys:
            value = contract.keys[key].resolve(target.values.get(key))
            if value is not None:
                env[key] = value
                injected.append(key)
        return Launch(self.root, target, task, env, injected)
