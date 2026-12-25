"""Parse project requirements and evaluate them without disclosing stored values."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from keynest.model import ScalarValue, SecretMap, is_valid_bash_name

__all__ = ["Contract", "Requirement", "Task", "parse_contract", "setup_values"]


@dataclass(frozen=True)
class Requirement:
    """One environment key. Only explicitly public configuration can carry a default."""

    required: bool = True
    secret: bool = True
    type: str = "string"
    default: str | None = None
    choices: tuple[str, ...] = ()
    description: str = ""
    obtain: str = ""

    def problem(self, value: str | None) -> str | None:
        """Return a diagnostic that never quotes the value, even for parser errors."""
        if value is None or not value.strip():
            return "missing" if self.required else None
        if "\x00" in value:
            return "contains NUL"
        if self.choices and value not in self.choices:
            return "outside allowed choices"
        try:
            if self.type == "integer":
                int(value)
            elif self.type == "json":
                json.loads(value)
            elif self.type in ("url", "postgres-url"):
                url = urlsplit(value)
                if not url.hostname or not url.scheme or any(c.isspace() for c in value):
                    return f"invalid {self.type}"
                if self.type == "postgres-url" and url.scheme not in ("postgres", "postgresql"):
                    raise ValueError("Expected a PostgreSQL URL.")
                _ = url.port
        except (ValueError, RecursionError):
            return f"invalid {self.type}"
        return None

    def resolve(self, raw: ScalarValue) -> str | None:
        """Treat blank and null values as absent."""
        return self.default if raw is None or not str(raw).strip() else str(raw)


@dataclass(frozen=True)
class Task:
    """Reviewed argument vector and explicit environment key selection."""

    command: tuple[str, ...]
    keys: tuple[str, ...]


@dataclass(frozen=True)
class Contract:
    """Validated repository settings, also supporting routing-only markers."""

    folder: str
    default_map: str | None = None
    keys: dict[str, Requirement] = field(default_factory=dict)
    tasks: dict[str, Task] = field(default_factory=dict)

    def problems(self, target: SecretMap, subset: tuple[str, ...] | None = None) -> dict[str, str]:
        """Report missing and invalid entries in the requested scope."""
        result = {}
        for key in self.keys if subset is None else subset:
            spec = self.keys[key]
            if problem := spec.problem(spec.resolve(target.values.get(key))):
                result[key] = problem
        return result

    def report(self, target: SecretMap) -> str:
        """Describe readiness by key name only."""
        problems = self.problems(target)
        lines = [f"{target.path}  ({target.backend})"]
        for key, spec in self.keys.items():
            raw = target.values.get(key)
            status = "present"
            if raw is None or not str(raw).strip():
                status = "public default" if spec.default is not None else "optional, unset"
            lines.append(f"  {key}  {problems.get(key, status)}")
        lines.append(f"{len(problems)} issue(s)" if problems else "Ready")
        return "\n".join(lines)


def setup_values(contract: Contract, target: SecretMap, prompt: Callable[[str], str | None]) -> dict[str, str]:
    """Collect all repairs before making any change. Cancellation discards partial input."""
    values = {}
    for key, problem in contract.problems(target).items():
        spec = contract.keys[key]
        if not spec.required:
            continue
        hints = [spec.description, spec.obtain, ", ".join(spec.choices)]
        hint = " · ".join(part for part in hints if part)
        value = prompt(f"{key} ({problem}, {spec.type}) {hint}: ")
        if value is None:
            raise ValueError("Cancelled. No changes saved.")
        if reason := spec.problem(value):
            raise ValueError(f"{key}: {reason}. No changes saved.")
        values[key] = value
    return values


def table(raw: object, label: str) -> dict[str, object]:
    """Require a TOML table."""
    if not isinstance(raw, dict):
        raise ValueError(f"Expected a table for {label}.")
    return raw


def printable(raw: object, label: str) -> str:
    """Validate a nonempty single-line field displayed in terminal prompts."""
    if not isinstance(raw, str) or not raw.strip() or not raw.isprintable():
        raise ValueError(f"Expected a non-empty printable string for {label}.")
    return raw


def strings(raw: object, label: str) -> tuple[str, ...]:
    """Validate a TOML string array."""
    if not isinstance(raw, list):
        raise ValueError(f"Expected a string array for {label}.")
    return tuple(printable(value, label) for value in raw)


def parse_requirement(key: str, raw: object) -> Requirement:
    """Reject typos, secret literals and invalid public defaults."""
    if not is_valid_bash_name(key) or not key.isascii() or not key.isidentifier():
        raise ValueError("Contract keys must be portable environment names.")
    data = table(raw, key)
    if set(data) - {"type", "required", "secret", "description", "obtain", "default", "choices"}:
        raise ValueError(f"Unknown field for {key}.")
    required = data.get("required", True)
    secret = data.get("secret", True)
    if not isinstance(required, bool) or not isinstance(secret, bool):
        raise ValueError(f"{key}: required and secret must be booleans.")
    kind = printable(data.get("type", "string"), key)
    if kind not in ("string", "integer", "url", "postgres-url", "json"):
        raise ValueError(f"{key}: unsupported type.")
    if secret and ("default" in data or "choices" in data):
        raise ValueError(f"{key}: defaults and choices require secret = false.")
    spec = Requirement(
        required,
        secret,
        kind,
        printable(data["default"], key) if "default" in data else None,
        strings(data.get("choices", []), key),
        printable(data["description"], key) if "description" in data else "",
        printable(data["obtain"], key) if "obtain" in data else "",
    )
    if spec.default is not None and spec.problem(spec.default):
        raise ValueError(f"{key}: invalid public default.")
    return spec


def parse_contract(data: dict[str, object]) -> Contract:
    """Validate both .keynest and [tool.keynest] using one strict schema."""
    if set(data) - {"folder", "default_map", "keys", "tasks"}:
        raise ValueError("Unknown key(s) in keynest settings. Only folder, default_map, keys and tasks are allowed.")
    folder = printable(data.get("folder"), "folder").strip()
    name = printable(data["default_map"], "default_map").strip() if "default_map" in data else None
    keys = {key: parse_requirement(key, raw) for key, raw in table(data.get("keys", {}), "keys").items()}
    if len({key.upper() for key in keys}) != len(keys):
        raise ValueError("Key names must also be unique on case-insensitive platforms.")
    tasks = {}
    for label, raw in table(data.get("tasks", {}), "tasks").items():
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", label):
            raise ValueError("Invalid task name.")
        task = table(raw, label)
        if set(task) != {"command", "keys"}:
            raise ValueError(f"{label} needs exactly command and keys.")
        command = strings(task["command"], label)
        selected = strings(task["keys"], label)
        if not command or len(set(selected)) != len(selected) or set(selected) - keys.keys():
            raise ValueError(f"{label}: provide a command and unique, declared keys.")
        tasks[label] = Task(command, selected)
    return Contract(folder, name, keys, tasks)
