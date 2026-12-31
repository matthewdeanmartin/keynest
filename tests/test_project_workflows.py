"""Acceptance tests for local project workflows using disposable stores and plain children."""

from __future__ import annotations

import getpass
import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from keynest.backends.base import SecretMapNotFound
from keynest.backends.os_keyring import OsKeyringBackend
from keynest.cli import main
from keynest.model import SecretMap
from keynest.services import adoption, repo_context
from keynest.services.audit import AuditLog
from keynest.services.contract import Requirement, parse_contract
from keynest.services.dotenv_parser import parse_dotenv
from keynest.services.project import Project

pytestmark = pytest.mark.usefixtures("mem_keyring", "devsecrets_home")

SETTINGS = """folder = "demo"
default_map = "local"

[keys.DB]
type = "postgres-url"
description = "Development database"

[keys.TOKEN]
obtain = "https://example.org/settings"

[keys.MODE]
secret = false
default = "debug"
choices = ["debug", "quiet"]

[keys.OPTIONAL]
required = false
type = "json"
"""


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a checkout without a network connection or actual Git history."""
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KEYNEST_NO_REPO", raising=False)
    return tmp_path


@pytest.mark.integration
def test_hidden_entry_and_previews(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """No previews prompt, start probes, print values or write audit records."""
    with patch("getpass.getpass", return_value="sensitive-data") as prompt:
        assert main(["set", "dev", "TOKEN", "--dry-run"]) == 0
        prompt.assert_not_called()
        assert main(["set", "dev", "TOKEN"]) == 0
        prompt.assert_called_once()
    assert main(["get", "dev", "TOKEN", "--dry-run"]) == 0
    assert not AuditLog().events()
    with patch("keynest.cli.get_backend") as backend, patch("keynest.services.aws_wizard.AwsSetupWizard") as wizard:
        assert main(["health", "--dry-run"]) == 0
        assert main(["aws-setup", "--dry-run", "--yes"]) == 0
        backend.assert_not_called()
        wizard.assert_not_called()
    with patch("getpass.getpass", side_effect=getpass.GetPassWarning):
        assert main(["set", "dev", "OTHER"]) == 1
    assert "sensitive-data" not in capsys.readouterr().out
    assert not (repo / ".keynest").exists()


@pytest.mark.integration
def test_generate_search_and_collisions(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Check explicit opt-in for regenerating, replacing maps, importing and exporting."""
    backend = OsKeyringBackend()
    assert main(["generate", "app/dev", "KEY", "--kind", "hex"]) == 0
    original = str(backend.get_secret_map("app", "dev").values["KEY"])
    assert len(original) == 64
    assert main(["generate", "app/dev", "KEY"]) == 1
    assert main(["set", "app/copy", "X", "different"]) == 0
    assert main(["duplicate", "app/dev", "copy"]) == 1
    assert backend.get_secret_map("app", "copy").values == {"X": "different"}
    assert main(["duplicate", "app/dev", "copy", "--force"]) == 0
    assert original not in capsys.readouterr().out
    assert main(["list", "--search", "DeV"]) == 0
    assert capsys.readouterr().out.strip() == "/app/dev"
    path = repo / ".env"
    path.write_text("KEY=replacement", encoding="utf-8")
    assert main(["import-env", "app/dev", ".env"]) == 1
    assert backend.get_secret_map("app", "dev").values == {"KEY": original}
    assert main(["import-env", "app/dev", ".env", "--force"]) == 0
    export = ["export-env", "app/copy", ".env", "--i-understand-this-is-less-safe"]
    assert main(export) == 1
    assert path.read_text(encoding="utf-8") == "KEY=replacement"
    assert main([*export, "--force"]) == 0
    assert original in path.read_text(encoding="utf-8")


@pytest.mark.integration
def test_adoption_round_trip(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Adoption is explicit, selective and secret-free outside the destination."""
    env = repo / ".env"
    text = "TOKEN=sensitive-data\nMODE=debug\n"
    env.write_text(text, encoding="utf-8")
    (repo / ".env.production").write_text("TOKEN=production-value", encoding="utf-8")
    (repo / ".env.example").write_text("TOKEN=example", encoding="utf-8")
    (repo / ".venv").mkdir()
    (repo / ".venv" / ".env").write_text("PRIVATE=skip", encoding="utf-8")
    (repo / ".env.bad").write_bytes(b"\xff")
    marker = repo / ".keynest"
    assert main(["adopt"]) == 0
    assert main(["adopt", "--apply"]) == 1
    for path in [".env.example", ".env.bad", "../.env", ".venv/.env"]:
        assert main(["adopt", "--file", path, "--apply"]) == 1
    args = ["adopt", "--file", ".env", "--key", "TOKEN"]
    assert main(args) == 0
    assert main([*args, "--apply", "--dry-run"]) == 0
    assert not marker.exists()
    assert not OsKeyringBackend().list_secret_maps()
    assert main([*args, "--apply"]) == 0
    assert main(["doctor"]) == 0
    contents = marker.read_text(encoding="utf-8")
    assert "[keys.TOKEN]" in contents and "MODE" not in contents
    assert env.read_text(encoding="utf-8") == text
    assert OsKeyringBackend().get_secret_map(repo.name, "dev").values == {"TOKEN": "sensitive-data"}
    output = capsys.readouterr()
    assert "Conflicting definitions: TOKEN" in output.out
    assert "Verified 1" in output.out
    for value in ["sensitive-data", "production-value"]:
        assert value not in contents + output.out + output.err


@pytest.mark.integration
def test_template_names_only(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Use a template to set up a fresh checkout without storing its placeholders."""
    (repo / ".env.example").write_text("\ufeffTOKEN=placeholder\n", encoding="utf-8")
    args = ["adopt", "--file", ".env.example", "--contract-only"]
    with patch.object(OsKeyringBackend, "get_secret_map") as read:
        assert main(args) == 0
        assert not (repo / ".keynest").exists()
        assert main([*args, "--apply"]) == 0
        read.assert_not_called()
    assert "[keys.TOKEN]" in (repo / ".keynest").read_text(encoding="utf-8")
    assert main(["doctor"]) == 1
    assert "placeholder" not in capsys.readouterr().out


@pytest.mark.integration
def test_existing_settings_and_conflicts(repo: Path) -> None:
    """Do not overwrite project files or key values without approval."""
    marker = repo / ".keynest"
    marker.write_text(SETTINGS, encoding="utf-8")
    env = repo / ".env"
    env.write_text("TOKEN=before\nTOKEN=after", encoding="utf-8")
    apply = ["adopt", "--apply", "--file", ".env"]
    assert main(apply) == 1
    assert main([*apply, "--force"]) == 0
    env.write_text("TOKEN=changed", encoding="utf-8")
    assert main(apply) == 1
    assert OsKeyringBackend().get_secret_map("demo", "local").values == {"TOKEN": "after"}
    assert marker.read_text(encoding="utf-8") == SETTINGS


def test_readback_failure(tmp_path: Path) -> None:
    """Never generate a marker when storage verification fails."""
    source = adoption.Source(".env", parse_dotenv("SECRET=hidden"))
    backend = Mock()
    target = SecretMap("os-keyring", "sample", "dev")
    backend.get_secret_map.return_value = SecretMap("os-keyring", "sample", "dev")
    with pytest.raises(ValueError, match="verification failed"):
        adoption.adopt(tmp_path, backend, target, source, None)
    assert not (tmp_path / ".keynest").exists()


@pytest.mark.parametrize(
    "data",
    [
        {"keys": {"K": {"default": "sensitive-data"}}},
        {"keys": {"K": {"value": "literal"}}},
        {"keys": {"K": {"required": "yes"}}},
        {"keys": {"K": {"type": "typo"}}},
        {"keys": {"K": {"secret": False, "type": "integer", "default": "oops"}}},
        {"keys": {"K": {}, "k": {}}},
        {"keys": {"bad-key": {}}},
        {"tasks": {"x": {"command": "shell", "keys": []}}},
        {"tasks": {"x": {"command": ["tool"], "keys": ["UNKNOWN"]}}},
        {"tasks": {"x": {"command": ["tool"]}}},
        {"tasks": {"x": {"command": [], "keys": []}}},
    ],
)
def test_reject_invalid_contract(data: dict[str, object]) -> None:
    """Fail closed on unsafe or ambiguous configuration."""
    with pytest.raises(ValueError):
        parse_contract({"folder": "app", **data})


@pytest.mark.integration
def test_setup_is_atomic_and_redacted(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Discard all answers on cancellation, validate without revealing values and skip optional keys."""
    (repo / ".keynest").write_text(SETTINGS, encoding="utf-8")
    assert main(["doctor"]) == 1
    with patch("getpass.getpass", side_effect=["postgres://db/app", EOFError]) as answers:
        assert main(["setup", "--dry-run"]) == 0
        answers.assert_not_called()
        assert main(["setup"]) == 1
    backend = OsKeyringBackend()
    with pytest.raises(SecretMapNotFound):
        backend.get_secret_map("demo", "local")
    with patch("getpass.getpass", return_value="postgres://db:sensitive-data/app"):
        assert main(["setup"]) == 1
    with patch("getpass.getpass", side_effect=["postgres://db/app", "sensitive-data"]) as answers:
        assert main(["setup"]) == 0
        assert answers.call_count == 2
    assert main(["doctor"]) == 0
    assert main(["doctor", "--map", "other"]) == 1
    assert set(backend.get_secret_map("demo", "local").values) == {"DB", "TOKEN"}
    output = capsys.readouterr()
    assert "sensitive-data" not in output.out + output.err
    assert "public default" in output.out and "optional, unset" in output.out


@pytest.mark.integration
def test_project_priority_and_failure(repo: Path) -> None:
    """Project commands reject a broken higher-priority section before fallback."""
    (repo / ".keynest").write_text(SETTINGS, encoding="utf-8")
    config = repo / "pyproject.toml"
    config.write_text('[tool.keynest]\nfolder="other"\n[tool.keynest.keys.NEW]\n', encoding="utf-8")
    assert main(["set", "dev", "NEW", "ok"]) == 0
    assert main(["doctor"]) == 0
    config.write_text('[tool.keynest]\nfolder="other"\n[tool.keynest.keys.NEW]\nvalue="x"', encoding="utf-8")
    assert main(["doctor"]) == 1
    assert main(["setup"]) == 1
    assert main(["doctor", "--no-repo"]) == 1


@pytest.mark.integration
def test_start_scoped_real_child(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exercise argument fidelity, root, ambient filtering, approval and returned exit code."""
    (repo / "check.py").write_text(
        "import os, sys\n"
        "assert sys.argv[1:] == ['a b', '$TOKEN']\n"
        "assert os.environ['TOKEN'] == 'sensitive-data'\n"
        "assert os.environ['MODE'] == 'debug'\n"
        "assert not {'DB','UNDECLARED','AMBIENT','OPTIONAL'}.intersection(os.environ)\n"
        "sys.exit(17)\n",
        encoding="utf-8",
    )
    command = json.dumps([sys.executable, "-X", "utf8", "check.py", "a b", "$TOKEN"])
    marker = repo / ".keynest"
    marker.write_text(
        SETTINGS + f'\n[tasks.serve]\ncommand={command}\nkeys=["TOKEN","MODE","OPTIONAL"]', encoding="utf-8"
    )
    nested = repo / "src"
    nested.mkdir()
    monkeypatch.chdir(nested)
    monkeypatch.setenv("AMBIENT", "sensitive-data")
    monkeypatch.setenv("OPTIONAL", "ambient")
    with patch("builtins.input", return_value="no") as approval:
        assert main(["start"]) == 1
        approval.assert_not_called()
        assert main(["set", "local", "TOKEN", "sensitive-data"]) == 0
        assert main(["set", "local", "UNDECLARED", "private"]) == 0
        assert main(["start", "--dry-run"]) == 0
        approval.assert_not_called()
        assert main(["start"]) == 1
        assert not AuditLog().events()
        approval.return_value = "yes"
        assert main(["start", "serve"]) == 17
        assert os.environ["OPTIONAL"] == "ambient"
        marker.write_text(SETTINGS + '\n[tasks.serve]\ncommand=["changed"]\nkeys=[]', encoding="utf-8")
        approval.return_value = "no"
        assert main(["start"]) == 1
        assert approval.call_count == 3
    output = capsys.readouterr()
    assert "sensitive-data" not in output.err + output.out
    assert '["changed"]' in output.err
    assert [event.action for event in AuditLog().events()] == ["start"]


@pytest.mark.integration
def test_validation_and_empty_scope(repo: Path) -> None:
    """Empty tasks need no secret material and typed validators return fixed diagnostics."""
    assert Requirement(type="integer").problem("abc")
    assert Requirement(type="json").problem("{")
    assert Requirement(type="url").problem("https://host") is None
    assert Requirement(type="postgres-url").problem("https://host")
    assert Requirement(choices=("ok",)).problem("other")
    (repo / ".keynest").write_text('folder="demo"\n[tasks.docs]\ncommand=["docs"]\nkeys=[]', encoding="utf-8")
    backend = OsKeyringBackend()
    with patch.object(backend, "get_secret_map") as read:
        launch = Project.open(repo_context.RepoContext(repo), backend).prepare("docs")
        assert not launch.injected
        read.assert_not_called()


def test_prepare_uses_only_declared_keys_without_starting_a_child(tmp_path: Path) -> None:
    contract = parse_contract(
        {
            "folder": "demo",
            "keys": {"TOKEN": {}, "UNUSED": {}},
            "tasks": {"preview": {"command": ["python", "preview.py"], "keys": ["TOKEN"]}},
        }
    )
    backend = Mock(backend_id="os-keyring")
    backend.get_secret_map.return_value = SecretMap("os-keyring", "demo", "local", {"TOKEN": "demo", "UNUSED": "hide"})
    project = Project(tmp_path, contract, backend, "demo", "local")
    launch = project.prepare("preview")
    assert launch.injected == ["TOKEN"]
    assert "hide" not in launch.preview() and "UNUSED" not in launch.environment
    with pytest.raises(ValueError, match="Unknown task"):
        project.prepare("missing")
